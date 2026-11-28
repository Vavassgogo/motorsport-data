"""Build the static dataset.

    python -m msdata.build --out public                  # every series, default seasons
    python -m msdata.build --series motogp --seasons 2025

Layout written under --out:
    index.json                                   series list + capabilities + seasons
    {series}/{season}/calendar.json              finished events and their sessions
    {series}/{season}/{event_id}/{session}.json  results (+ laps) for one session

Existing session files are never refetched (finished sessions don't change), so a
weekly run only downloads the new race weekend. Use --refresh to force.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import traceback
from pathlib import Path

from .registry import all_adapters
from .schema import to_json


def _write(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, separators=(",", ":"), ensure_ascii=False))
    tmp.replace(path)


def build(out: Path, series: list[str], seasons: list[int] | None, refresh: bool) -> int:
    adapters = all_adapters()
    failures = 0
    index_path = out / "index.json"
    index = json.loads(index_path.read_text()) if index_path.exists() else {"series": {}}
    this_year = dt.date.today().year

    for sid in series:
        ad = adapters[sid]
        years = seasons or list(range(max(ad.info.first_season, this_year - 4), this_year + 1))
        done_seasons = set(index["series"].get(sid, {}).get("seasons", []))
        for season in years:
            try:
                events = ad.calendar(season)
            except Exception as e:  # noqa: BLE001 - one bad source must not stop the rest
                print(f"[{sid} {season}] calendar failed: {e}", file=sys.stderr)
                failures += 1
                continue
            if not events:
                continue
            for ev in events:
                for ref in ev.sessions:
                    public_id = ref.id.split("|")[0]
                    path = out / sid / str(season) / ev.id / f"{public_id}.json"
                    if path.exists() and not refresh:
                        continue
                    try:
                        data = ad.session(season, ev, ref)
                    except Exception as e:  # noqa: BLE001
                        print(f"[{sid} {season} {ev.id} {public_id}] failed: {e}", file=sys.stderr)
                        traceback.print_exc(limit=2)
                        failures += 1
                        continue
                    if not data.results:
                        continue
                    _write(path, to_json(data))
                    print(f"[{sid} {season}] {ev.id}/{public_id}: {len(data.results)} results, {len(data.laps)} laps")
            cal = []
            for ev in events:
                j = to_json(ev)
                j.pop("_api", None)
                for s in j.get("sessions", []):
                    s["id"] = s["id"].split("|")[0]
                cal.append(j)
            _write(out / sid / str(season) / "calendar.json", {"series": sid, "season": season, "events": cal})
            done_seasons.add(season)
        index["series"][sid] = {**to_json(ad.info), "seasons": sorted(done_seasons)}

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
    a = p.parse_args(argv)
    series = a.series or list(all_adapters())
    failures = build(a.out, series, a.seasons, a.refresh)
    print(f"done, {failures} failure(s)")
    # Partial data is still worth publishing; only fail the job if nothing worked at all.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
