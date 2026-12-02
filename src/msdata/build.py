"""Build the static dataset.

    python -m msdata.build --out public                  # every series, default seasons
    python -m msdata.build --series motogp --seasons 2025

Layout written under --out:
    index.json                                   series list + capabilities + seasons
    {series}/{season}/calendar.json              finished events and their sessions
    {series}/upcoming.json                       events still to run this season (where the source publishes them)
    {series}/{season}/drivers.json               season stats per driver (results, on-track passes)
    {series}/{season}/{event_id}/{session}.json  results (+ laps) for one session

Existing session files are never refetched (finished sessions don't change), so a
weekly run only downloads the new race weekend. Use --refresh to force.
"""
from __future__ import annotations

import argparse
import datetime as dt
import time
import json
import sys
import traceback
from pathlib import Path

from .registry import all_adapters
from . import http
from .schema import SessionType, to_json
from .stats import season_stats


def _write(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, separators=(",", ":"), ensure_ascii=False))
    tmp.replace(path)


def _version(path: Path) -> int:
    try:
        return int(json.loads(path.read_text()).get("adapter_version", 1))
    except (ValueError, OSError):
        return 0


LAP_RETRY_DAYS = 120


def _has_laps(path: Path) -> bool:
    """Real lap timing: laps synthesized from the classification don't count."""
    try:
        d = json.loads(path.read_text())
        return bool(d.get("laps")) and not d.get("approximate")
    except (OSError, ValueError):
        return False


def _is_approximate(path: Path) -> bool:
    try:
        d = json.loads(path.read_text())
        return bool(d.get("laps")) and bool(d.get("approximate"))
    except (OSError, ValueError):
        return False


def fallback_only(ad, season: int) -> bool:
    """True when a FallbackAdapter answered this season from its fallback source.
    Adapters without a fallback never qualify."""
    fallback = getattr(ad, "fallback", None)
    return fallback is not None and getattr(ad, "_used", {}).get(season) is fallback


def _seasons_with_laps(series_dir: Path) -> set[int]:
    """Seasons whose calendar marks at least one session with laps (from earlier runs)."""
    out = set()
    for cal in series_dir.glob("*/calendar.json"):
        try:
            c = json.loads(cal.read_text())
        except (OSError, ValueError):
            continue
        if any(s.get("laps") for e in c.get("events", []) for s in e.get("sessions", [])):
            out.add(int(cal.parent.name))
    return out


def _series_has_laps(series_dir: Path) -> bool:
    return bool(_seasons_with_laps(series_dir))


def _missing_laps(path: Path, ad, ref, ev) -> bool:
    """A recent race saved without lap timing, from a source that publishes it:
    the timing usually arrives a few days after the results, so fetch it again."""
    if not path.exists() or not ad.info.capabilities.laps or ref.type not in (SessionType.RACE, SessionType.SPRINT):
        return False
    try:
        age = (dt.date.today() - dt.date.fromisoformat(ev.date)).days
    except (TypeError, ValueError):
        return False
    if age > LAP_RETRY_DAYS:
        return False
    return not _has_laps(path)


def build(out: Path, series: list[str], seasons: list[int] | None, refresh: bool,
          budget_min: float | None = None) -> int:
    adapters = all_adapters()
    deadline = time.monotonic() + budget_min * 60 if budget_min else None
    failures = 0
    index_path = out / "index.json"
    index = json.loads(index_path.read_text()) if index_path.exists() else {"series": {}}
    this_year = dt.date.today().year

    for sid in series:
        ad = adapters[sid]
        # Most sources keep the last five seasons; some (F1) go back to their first season.
        oldest = ad.info.first_season if getattr(ad, "full_history", False) else max(ad.info.first_season, this_year - 4)
        # Newest first, so a time-budgeted run spends its time on recent seasons.
        years = seasons or list(range(this_year, oldest - 1, -1))
        done_seasons = set(index["series"].get(sid, {}).get("seasons", []))
        laps_seasons: set[int] = set()
        for season in years:
            if deadline and time.monotonic() > deadline:
                break
            try:
                events = ad.calendar(season)
            except Exception as e:  # noqa: BLE001 - one bad source must not stop the rest
                print(f"[{sid} {season}] calendar failed: {e}", file=sys.stderr)
                failures += 1
                continue
            if not events:
                continue
            # A results-only fallback must not replace a season already published with
            # lap timing (its calendar would hide the timed sessions).
            if fallback_only(ad, season) and season in _seasons_with_laps(out / sid):
                print(f"[{sid} {season}] primary source unavailable; keeping the published timed season")
                done_seasons.add(season)
                laps_seasons.add(season)
                continue
            for ev in events:
                for ref in ev.sessions:
                    public_id = ref.id.split("|")[0]
                    path = out / sid / str(season) / ev.id / f"{public_id}.json"
                    retry_laps = _missing_laps(path, ad, ref, ev)
                    if path.exists() and not refresh and _version(path) >= ad.version and not retry_laps:
                        continue
                    if deadline and time.monotonic() > deadline:
                        print(f"time budget reached; stopping before {sid} {season} {ev.id}")
                        break
                    try:
                        http.BYPASS_CACHE_READS = retry_laps
                        data = ad.session(season, ev, ref)
                    except Exception as e:  # noqa: BLE001
                        print(f"[{sid} {season} {ev.id} {public_id}] failed: {e}", file=sys.stderr)
                        traceback.print_exc(limit=2)
                        failures += 1
                        continue
                    finally:
                        http.BYPASS_CACHE_READS = False
                    if not data.results:
                        continue
                    if (not data.laps or data.approximate) and _has_laps(path):
                        # A source can disappear (Al Kamel moved ELMS to a private app):
                        # never replace timed data with a results-only fallback.
                        print(f"[{sid} {season}] {ev.id}/{public_id}: kept the saved copy with lap timing")
                        continue
                    data.adapter_version = ad.version
                    _write(path, to_json(data))
                    print(f"[{sid} {season}] {ev.id}/{public_id}: {len(data.results)} results, {len(data.laps)} laps")
            cal = []
            any_laps = False
            for ev in events:
                j = to_json(ev)
                j.pop("_api", None)
                for s in j.get("sessions", []):
                    s["id"] = s["id"].split("|")[0]
                    # Lets the apps grey out sessions a time-budgeted run hasn't fetched yet,
                    # and the replay app list only sessions it can actually replay.
                    spath = out / sid / str(season) / ev.id / f"{s['id']}.json"
                    s["available"] = spath.exists()
                    s["laps"] = _has_laps(spath)
                    any_laps |= s["laps"]
                    # Approximate replays get their own flag: apps that don't know it keep
                    # hiding the session, apps that do can list it with a label.
                    if _is_approximate(spath):
                        s["approx"] = True
                cal.append(j)
            _write(out / sid / str(season) / "calendar.json", {"series": sid, "season": season, "events": cal})
            try:
                _write(out / sid / str(season) / "drivers.json", season_stats(out / sid / str(season)))
            except Exception as e:  # noqa: BLE001 - stats are extra; never block the data
                print(f"[{sid} {season}] driver stats failed: {e}", file=sys.stderr)
            done_seasons.add(season)
            if any_laps:
                laps_seasons.add(season)
        try:
            nxt = ad.upcoming(this_year)
            _write(out / sid / "upcoming.json", {"series": sid, "season": this_year, "events": nxt,
                                                "schedule": bool(getattr(ad, "publishes_schedule", False))})
        except Exception as e:  # noqa: BLE001 - a schedule is a nice-to-have
            print(f"[{sid}] upcoming failed: {e}", file=sys.stderr)
        info = to_json(ad.info)
        # What the published data holds, not what the source promises: a series is
        # replayable when at least one of its sessions carries lap timing.
        info["capabilities"]["laps"] = bool(laps_seasons) or _series_has_laps(out / sid)
        info["laps_seasons"] = sorted(laps_seasons | _seasons_with_laps(out / sid))
        index["series"][sid] = {**info, "seasons": sorted(done_seasons)}

    index["generated_utc"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    index["schema_version"] = 1
    _write(index_path, index)
    return failures


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", type=Path, default=Path("public"))
    p.add_argument("--series", nargs="*", default=None, help="series ids (default: all)")
    p.add_argument("--seasons", nargs="*", type=int, default=None)
    p.add_argument("--refresh", action="store_true")
    p.add_argument("--budget-min", type=float, default=None,
                   help="stop fetching new sessions after this many minutes (publish what's done)")
    a = p.parse_args(argv)
    series = a.series or list(all_adapters())
    failures = build(a.out, series, a.seasons, a.refresh, a.budget_min)
    print(f"done, {failures} failure(s)")
    # Partial data is still worth publishing; only fail the job if nothing worked at all.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
