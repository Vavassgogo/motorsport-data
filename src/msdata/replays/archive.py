"""WEC, European and Asian Le Mans Series lap timing, from the public archive of Al Kamel
timing sheets at github.com/tobi/imsa_data (MotorsportDB).

The series' own timing sites no longer offer the CSV files; the archive kept them. Only
file listing and raw files are read, with git, which needs no API key."""
from __future__ import annotations

import csv
import datetime as dt
import io
import re
import subprocess
import tempfile
from collections import Counter

from ..http import FetchError, fetch
from ..schema import Competitor, Lap, Result, SessionData, Status
from ..util import parse_clock, slug

REPO = "https://github.com/tobi/imsa_data"
RAW = "https://raw.githubusercontent.com/tobi/imsa_data/HEAD/"
SERIES = ("wec", "elms", "alms")
_FILE = re.compile(r"^data/(\w+)/(\d{4})/[^/]+/(\d{8})\d{4}-(race(?:-20\d)?(?:-hour-\d+)?)-laps\.csv$")
_listing: list[str] | None = None


def listing() -> list[str]:
    global _listing
    if _listing is None:
        _listing = []
        try:
            with tempfile.TemporaryDirectory() as tmp:
                run = lambda *a: subprocess.run(["git", *a], check=True, capture_output=True, text=True, timeout=600)  # noqa: E731
                run("clone", "-q", "--depth", "1", "--filter=blob:none", "--no-checkout", REPO, tmp)
                _listing = run("-C", tmp, "ls-tree", "-r", "--name-only", "HEAD",
                               *[f"data/{s}" for s in SERIES]).stdout.splitlines()
        except (subprocess.SubprocessError, OSError) as e:
            print(f"[archive] listing failed: {e}")
    return _listing


def _rows(path: str) -> list[dict[str, str]]:
    text = fetch(RAW + path).decode("utf-8-sig", "replace")
    rows = list(csv.reader(io.StringIO(text)))
    head = [h.strip() for h in rows[0]] if rows else []
    return [{head[i]: v.strip() for i, v in enumerate(r) if i < len(head)} for r in rows[1:] if any(r)]


def candidates(files: list[str], series: str, date: str) -> list[str]:
    """Race lap files of a meeting (its last day is `date`), oldest first. The full race is
    in the last hour's file; support races ("race-201" without hours) are told apart by it."""
    day = dt.date.fromisoformat(date)
    found = []
    for f in files:
        m = _FILE.match(f)
        if not m or m.group(1) != series:
            continue
        d = dt.date(int(m.group(3)[:4]), int(m.group(3)[4:6]), int(m.group(3)[6:]))
        if 0 <= (day - d).days <= 1:
            found.append((f, "hour" in m.group(4)))
    hours = [f for f, h in found if h]
    return sorted(hours or [f for f, _ in found], key=lambda f: f.rsplit("/", 1)[-1])


def _name(n: str) -> str:
    return " ".join(w.capitalize() if w.isupper() and len(w) > 1 else w for w in n.split())


def read_laps(rows: list[dict[str, str]]) -> list[Lap]:
    out = []
    for r in rows:
        if not r.get("LAP_NUMBER", "").isdigit():
            continue
        secs = [parse_clock(r.get(k)) for k in ("S1", "S2", "S3")]
        out.append(Lap(number=r["NUMBER"], lap=int(r["LAP_NUMBER"]), time_s=parse_clock(r.get("LAP_TIME")),
                       sectors=secs if any(s is not None for s in secs) else None,
                       pit=bool(r.get("CROSSING_FINISH_LINE_IN_PIT")), elapsed_s=parse_clock(r.get("ELAPSED")),
                       driver=_name(r["DRIVER_NAME"]) if r.get("DRIVER_NAME") else None, flag=r.get("FLAG_AT_FL") or None))
    return out


def fill(data: SessionData, date: str) -> bool:
    files = candidates(listing(), data.series, date)
    if not files:
        return False
    sid = data.session.id.split("|")[0]
    i = int(sid[4:]) - 1 if re.fullmatch(r"race\d", sid) else 0
    if i >= len(files) or (sid == "race" and len(files) > 1 and "hour" in files[0]):
        return False
    path = files[i]
    raw = _rows(path)
    laps = read_laps(raw)
    have = {lp.number for lp in laps}
    # the same car can be "7" in one source and "07" in the other
    ours = {r.number: next((n for n in have if n == r.number or n.lstrip("0") == r.number.lstrip("0")), None)
            for r in data.results}
    if len([n for n in ours.values() if n]) < 0.6 * len(data.results) or not laps:
        return False
    rename = {theirs: mine for mine, theirs in ours.items() if theirs}
    for lp in laps:
        lp.number = rename.get(lp.number, lp.number)
    sheet = _classification(listing(), path, laps, rename)
    _merge(data, sheet, raw, rename, laps)
    data.laps, data.sector_count, data.approximate, data.approx_real = laps, 3, None, None
    data.source_urls = list(data.source_urls or []) + [RAW + path]
    data.notes = list(data.notes or []) + ["Lap timing: Al Kamel Systems sheets, from the MotorsportDB archive "
                                           "(github.com/tobi/imsa_data)."]
    return True


def _classification(files: list[str], laps_path: str, laps: list[Lap], rename: dict[str, str]) -> dict[str, dict]:
    """number -> its row of the results sheet of the same hour, if that sheet is complete."""
    path = laps_path.replace("-laps.csv", "-results.csv")
    if path not in files:
        return {}
    try:
        rows = _rows(path)
    except FetchError:
        return {}
    longest = max(lp.lap for lp in laps)
    if max((int(r["LAPS"]) for r in rows if r.get("LAPS", "").isdigit()), default=0) < longest - 1:
        return {}                                   # an earlier hour under the same name
    return {rename.get(r["NUMBER"], r["NUMBER"]): r for r in rows if r.get("NUMBER")}


def _merge(data: SessionData, sheet: dict[str, dict], raw: list[dict], rename: dict[str, str], laps: list[Lap]) -> None:
    """Laps, times and cars onto the results; cars that ran outside the championship are
    added, so the replay shows the whole field."""
    known = {r.number: r for r in data.results}
    cls_of = {rename.get(r["NUMBER"], r["NUMBER"]): r.get("CLASS") or "" for r in raw}
    names: dict[str, Counter] = {}
    for n, r in known.items():
        if n in cls_of and r.car_class:
            names.setdefault(cls_of[n], Counter())[r.car_class] += 1
    done = Counter(lp.number for lp in laps)
    last = {lp.number: lp.elapsed_s for lp in laps if lp.elapsed_s is not None}
    for n, res in known.items():
        r = sheet.get(n, {})
        res.laps = int(r["LAPS"]) if r.get("LAPS", "").isdigit() else (done.get(n) or res.laps)
        res.time_s = parse_clock((r.get("TOTAL_TIME") or "").replace("'", ":")) or last.get(n) or res.time_s
        res.constructor = res.constructor or r.get("VEHICLE") or None
    most = max(done.values())
    flag = min((t for n, t in last.items() if done[n] == most), default=0.0)     # the winner's finish
    crews: dict[str, dict[str, str]] = {}
    for r in raw:
        if r.get("DRIVER_NAME"):
            crews.setdefault(rename.get(r["NUMBER"], r["NUMBER"]), {}).setdefault(slug(r["DRIVER_NAME"]), _name(r["DRIVER_NAME"]))
    teams = {rename.get(r["NUMBER"], r["NUMBER"]): (r.get("TEAM"), r.get("MANUFACTURER")) for r in raw}
    guests = [n for n in done if n not in known]
    guests.sort(key=lambda n: (-done[n], last.get(n, 1e9)))
    # Finishing place within the class, over every car that ran in it.
    order = sorted(done, key=lambda n: (int(sheet[n]["POSITION"]) if sheet.get(n, {}).get("POSITION", "").isdigit() else 999,
                                        -done[n], last.get(n, 1e9)))
    place: Counter = Counter()
    where: dict[str, int | None] = {}
    for n in order:
        ran = last.get(n, 0.0) >= flag - 1.0
        if ran:
            place[cls_of.get(n, "")] += 1
        where[n] = place[cls_of.get(n, "")] if ran else None
    # Only the WEC has cars outside its championship; elsewhere a missing car is one the
    # season article leaves out (Asian Le Mans 2022-24: whole classes).
    guest = True if data.series == "wec" else None
    for n in guests:
        r, c = sheet.get(n, {}), cls_of.get(n, "")
        label = names[c].most_common(1)[0][0] if c in names else (c.title() if c.isupper() and len(c) > 5 else c) or None
        ran = where[n] is not None
        data.results.append(Result(
            position=where[n], number=n,
            competitors=[Competitor(i, name) for i, name in crews.get(n, {}).items()],
            team=(teams.get(n) or (None,))[0] or None, constructor=r.get("VEHICLE") or (teams.get(n) or (None, None))[1] or None,
            car_class=label, status=Status.FINISHED if ran else Status.DNF_OTHER,
            laps=int(r["LAPS"]) if r.get("LAPS", "").isdigit() else done[n], time_s=last.get(n), guest=guest))
