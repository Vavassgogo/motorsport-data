"""Build the static dataset.

    python -m msdata.build --out public                  # every series, default seasons
    python -m msdata.build --series motogp --seasons 2025

Layout written under --out:
    index.json                                   series list + capabilities + seasons
    {series}/{season}/calendar.json              finished events and their sessions
    {series}/upcoming.json                       events still to run this season (where the source publishes them)
    {series}/{season}/drivers.json               season stats per driver (results, on-track passes)
    {series}/{season}/standings.json             official championship points, where the source prints the tables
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
from . import http, replays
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


def _source(path: Path) -> str | None:
    """Which adapter wrote a session file (None for files from before this was recorded)."""
    try:
        return json.loads(path.read_text()).get("adapter")
    except (ValueError, OSError):
        return None


def source_adapter(ad, season: int):
    """The adapter that actually answers for a season: a series with a fallback source
    is served by either, each with its own version number."""
    return getattr(ad, "_used", {}).get(season, ad)


def is_current(path: Path, used) -> bool:
    """A saved session needs no refetch: written by this adapter, at this version or later.
    Files from before the adapter was recorded go by their version number alone."""
    if not path.exists() or _version(path) < used.version:
        return False
    return _source(path) in (None, type(used).__name__)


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


def _approx_real(path: Path) -> list[str]:
    """What is real in an approximate replay (files from before this was recorded: the
    finishing order, the grid and the gaps)."""
    try:
        return json.loads(path.read_text()).get("approx_real") or ["order", "grid", "gaps"]
    except (OSError, ValueError):
        return ["order"]


def fallback_only(ad, season: int) -> bool:
    """True when a FallbackAdapter answered this season from its fallback source.
    Adapters without a fallback never qualify."""
    fallback = getattr(ad, "fallback", None)
    return fallback is not None and getattr(ad, "_used", {}).get(season) is fallback


def _seasons_with_laps(series_dir: Path, approximate: bool = False) -> set[int]:
    """Seasons whose calendar marks at least one session with lap timing (from earlier
    runs), or with an approximate replay."""
    out = set()
    for cal in series_dir.glob("*/calendar.json"):
        try:
            c = json.loads(cal.read_text())
        except (OSError, ValueError):
            continue
        if any(s.get("approx" if approximate else "laps") for e in c.get("events", []) for s in e.get("sessions", [])):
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


# Series whose lap timing comes from another place than their results, some time later.
REPLAY_TRIES = 5
LATE_TIMING = {"wec", "elms", "alms", "super-formula", "gtwc-europe", "dtm"}


def _needs_replay(path: Path, sid: str, ref, ev) -> bool:
    """A saved race with no lap timing that `replays` has not been tried on yet, or that
    may have real timing by now."""
    if not path.exists() or ref.type not in (SessionType.RACE, SessionType.SPRINT):
        return False
    try:
        d = json.loads(path.read_text())
    except (OSError, ValueError):
        return False
    if d.get("laps") and not d.get("approximate"):
        return False
    if d.get("replays", 0) < replays.VERSION and not (d.get("laps") and sid in ("f2", "f3")):
        return True
    # Only the finishing order was found. That can be a download that failed (Wikipedia
    # limits its rate), so look again on the next few builds.
    if d.get("approx_real") and "gaps" not in d["approx_real"] and d.get("replay_tries", 1) < REPLAY_TRIES:
        return True
    try:
        age = (dt.date.today() - dt.date.fromisoformat(ev.date)).days
    except (TypeError, ValueError):
        return False
    return sid in LATE_TIMING and age <= LAP_RETRY_DAYS


def _tries(path: Path) -> int:
    try:
        return int(json.loads(path.read_text()).get("replay_tries", 0))
    except (OSError, ValueError):
        return 0


def weaker(data, path: Path) -> bool:
    """The saved approximate replay has more real detail than the new one."""
    if not data.approximate or not _is_approximate(path):
        return False
    return len(set(_approx_real(path)) & {"grid", "gaps", "checkpoints"}) > \
        len(set(data.approx_real or ["order", "grid", "gaps"]) & {"grid", "gaps", "checkpoints"})


def _published_by_primary(series_dir: Path, season: int, events) -> bool:
    """The published season has events under ids the fallback doesn't use: it came from
    the primary source. (The fallback's own seasons keep growing round by round.)"""
    try:
        published = json.loads((series_dir / str(season) / "calendar.json").read_text())["events"]
    except (OSError, ValueError, KeyError):
        return False
    return bool({e["id"] for e in published} - {ev.id for ev in events})


def archive_is_fuller(sid: str, events, series_dir: Path, season: int) -> bool:
    """The fallback's calendar holds races the published season lacks, and the lap archive
    has every one of them: then it is the better source for the whole season."""
    try:
        published = json.loads((series_dir / str(season) / "calendar.json").read_text())["events"]
    except (OSError, ValueError, KeyError):
        return False
    if sid not in replays.archive.SERIES or len(events) <= len(published):
        return False
    files = replays.archive.listing()
    return all(replays.archive.candidates(files, sid, ev.date) for ev in events)


def save_standings(out: Path, sid: str, ad, season: int, refresh: bool = False) -> bool:
    """Official championship points, where a source prints the tables. Seasons before
    last year's are final: once saved they are left alone."""
    path = out / sid / str(season) / "standings.json"
    if season < dt.date.today().year - 1 and path.exists() and not refresh:
        return False
    try:
        table = ad.standings(season)
    except Exception as e:  # noqa: BLE001 - the apps fall back to points they work out
        print(f"[{sid} {season}] standings failed: {e}", file=sys.stderr)
        return False
    if not table:
        return False
    # Results read from the same article as the table can never be ahead of it.
    used = source_adapter(ad, season)
    same = "Wikipedia" in type(getattr(used, "base", used)).__name__
    _write(path, {"series": sid, "season": season, "same_source_as_results": same, **table})
    return True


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
                if (out / sid / str(season) / "calendar.json").exists():
                    save_standings(out, sid, ad, season, refresh)     # comes from another source
                continue
            if not events:
                continue
            # A results-only fallback must not replace a season already published with
            # lap timing (its calendar would hide the timed sessions).
            if fallback_only(ad, season) and season in _seasons_with_laps(out / sid) \
                    and _published_by_primary(out / sid, season, events) \
                    and not archive_is_fuller(sid, events, out / sid, season):
                print(f"[{sid} {season}] primary source unavailable; keeping the published timed season")
                done_seasons.add(season)
                laps_seasons.add(season)
                save_standings(out, sid, ad, season, refresh)
                continue
            for ev in events:
                for ref in ev.sessions:
                    public_id = ref.id.split("|")[0]
                    path = out / sid / str(season) / ev.id / f"{public_id}.json"
                    retry_laps = _missing_laps(path, ad, ref, ev)
                    used = source_adapter(ad, season)
                    want_replay = _needs_replay(path, sid, ref, ev)
                    if not refresh and is_current(path, used) and not retry_laps and not want_replay:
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
                    replays.fill(ad, season, ev, ref, data, out)
                    if weaker(data, path):
                        print(f"[{sid} {season}] {ev.id}/{public_id}: kept the saved, more detailed replay")
                        continue
                    if (not data.laps or data.approximate) and _has_laps(path):
                        # A source can disappear (Al Kamel moved ELMS to a private app):
                        # never replace timed data with a results-only fallback.
                        print(f"[{sid} {season}] {ev.id}/{public_id}: kept the saved copy with lap timing")
                        continue
                    data.adapter_version = used.version
                    _write(path, {**to_json(data), "adapter": type(used).__name__, "replays": replays.VERSION,
                                  "replay_tries": _tries(path) + 1})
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
                        s["approx_real"] = _approx_real(spath)
                cal.append(j)
            _write(out / sid / str(season) / "calendar.json", {"series": sid, "season": season, "events": cal})
            save_standings(out, sid, ad, season, refresh)
            try:
                _write(out / sid / str(season) / "drivers.json", season_stats(out / sid / str(season)))
            except Exception as e:  # noqa: BLE001 - stats are extra; never block the data
                print(f"[{sid} {season}] driver stats failed: {e}", file=sys.stderr)
            done_seasons.add(season)
            if any_laps:
                laps_seasons.add(season)
        try:
            nxt, up_season = ad.upcoming(this_year), this_year
            if not nxt and getattr(ad, "publishes_schedule", False):
                # Season over: show next season's opener as soon as its schedule is out.
                try:
                    later = ad.upcoming(this_year + 1)
                except Exception:  # noqa: BLE001 - not published yet
                    later = []
                if later:
                    nxt, up_season = later, this_year + 1
            _write(out / sid / "upcoming.json", {"series": sid, "season": up_season, "events": nxt,
                                                "schedule": bool(getattr(ad, "publishes_schedule", False))})
        except Exception as e:  # noqa: BLE001 - a schedule is a nice-to-have
            print(f"[{sid}] upcoming failed: {e}", file=sys.stderr)
        info = to_json(ad.info)
        # What the published data holds, not what the source promises. `timed_seasons` have
        # lap timing; `laps_seasons` have anything to replay, approximations included.
        info["capabilities"]["laps"] = bool(laps_seasons) or _series_has_laps(out / sid)
        info["timed_seasons"] = sorted(laps_seasons | _seasons_with_laps(out / sid))
        info["laps_seasons"] = sorted(set(info["timed_seasons"]) | _seasons_with_laps(out / sid, approximate=True))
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
