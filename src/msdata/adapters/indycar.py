"""NTT IndyCar Series: results from indycar.com's results data (the feed its results
pages load), laps from the official Section Data report (INDYCAR timing, PDF).

The Section Data report lists every lap of every car split into a dozen timing
sections; the sections add up to the lap time. Those sections are what the
replay moves the cars between.

Lap 1 is timed from each car's own crossing at the green flag, so the cars'
staggered positions in the rolling start are estimated from the grid (about
0.4 s a row-pair).
"""
from __future__ import annotations

import datetime as dt
import io
import re

from ..http import FetchError, fetch, fetch_json
from ..schema import (Capabilities, Circuit, Competitor, Event, Lap, Result, SeriesInfo, SessionData,
                      SessionRef, SessionType, Status)
from ..util import slug
from .base import Adapter

SITE = "https://www.indycar.com"
CDN = "http://www.imscdn.com/"
SERIES_ID = "b856a4f1-e85c-4fac-8c36-fd58d962227a"   # NTT INDYCAR SERIES on indycar.com
GRID_STAGGER_S = 0.4


def _status(text: str | None) -> Status:
    t = (text or "").lower()
    if t in ("running", ""):
        return Status.FINISHED
    if any(w in t for w in ("contact", "accident", "crash")):
        return Status.DNF_ACCIDENT
    if any(w in t for w in ("mechanical", "engine", "gearbox", "electrical", "suspension", "fuel", "brakes")):
        return Status.DNF_MECHANICAL
    if "did not start" in t or t == "dns":
        return Status.DNS
    return Status.DNF_OTHER


def _clock(text: str | None) -> float | None:
    if not text:
        return None
    parts = text.split(":")
    try:
        return sum(float(p) * 60 ** i for i, p in enumerate(reversed(parts)))
    except ValueError:
        return None


def parse_section_report(pdf_bytes: bytes) -> tuple[str | None, dict[str, list[tuple[int, list[float], float, bool]]]]:
    """-> (track name or None, car -> [(lap, section times, lap time, pitted)]).

    pypdf rather than pdfplumber: a report runs to 300 pages and pypdf reads it
    several times faster. It prints one value per line: lap, "T", the times, "S", speeds.
    """
    import pypdf
    reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
    # Wide tables (up to ~22 sections) continue on the next page: a lap's values are
    # the concatenation, in page order, of its row on each page.
    cars: dict[str, dict[int, list[float]]] = {}
    for page in reader.pages:
        text = page.extract_text() or ""
        m = re.search(r"Section Data for Car\s+(\w+)\s+-", text)
        if not m:
            continue
        lines = [x.strip() for x in text.splitlines()]
        first_t = next((i for i, x in enumerate(lines) if x == "T"), None)
        # Newer reports print one value per line; 2022-24 ones print a lap per line
        # ("1 T 3.3008 8.0375 ..."). Reading tokens covers both.
        header = " ".join(lines[:first_t]) if first_t else (lines[0] if lines else "")
        # The per-car pit-lane table ("PO to SF", "Alt S/F") has no track sections.
        if not header.strip() or re.match(r"^Lap\s+(PO to|Alt)", header):
            continue
        rows = cars.setdefault(m.group(1), {})
        toks = text.split()
        i = 0
        while i < len(toks) - 1:
            if toks[i].isdigit() and toks[i + 1] == "T":
                lap, j, vals = int(toks[i]), i + 2, []
                while j < len(toks) and re.fullmatch(r"\d+\.\d+", toks[j]):
                    vals.append(float(toks[j]))
                    j += 1
                if vals:
                    rows.setdefault(lap, []).extend(vals)
                i = j
            else:
                i += 1
    out = {}
    for car, by_lap in cars.items():
        if not by_lap:
            continue
        rows = sorted(by_lap.items())
        counts = sorted(len(v) for _, v in rows)
        n = counts[len(counts) // 2] - 1          # sections; the next value is the lap time
        laps = []
        for lap, vals in sorted(rows):
            # The lap time is the value that equals the sum of the sections before it.
            # Pit laps drop sections (pit-in) or start at pit out and add "PI to PO",
            # so their sections don't line up with the columns: keep the lap time only.
            k = next((i for i in range(1, len(vals)) if abs(sum(vals[:i]) - vals[i]) < 0.02), None)
            if k is not None:
                regular = k == n and len(vals) == n + 1
                # Lap 1 in 2022-24 reports carries the pit-lane column too: the cars that
                # started from the grid didn't stop, and their sections line up.
                if lap == 1 and k == n:
                    regular = True
                laps.append((lap, vals[:k] if regular else [], vals[k], not regular))
            elif len(vals) >= max(n + 1, 2):      # pit out: sections from pit exit, lap, then "PI to PO"
                laps.append((lap, [], vals[-2], True))
            elif vals:                    # pit in: sections up to pit entry, then the lap
                laps.append((lap, [], vals[-1], True))
        out[car] = laps
    return None, out


class IndyCarAdapter(Adapter):
    version = 3   # 3: 2022-24 reports print a lap per line; 2: pit columns on the same header

    def __init__(self):
        self.info = SeriesInfo(id="indycar", name="IndyCar Series", vehicle="car",
                               source="indycar.com results and INDYCAR Section Data reports",
                               capabilities=Capabilities(results=True, grid=True, laps=True, sectors=True),
                               spec_series=True, first_season=2022)
        self._seasons: dict[int, dict] = {}
        self._details: dict[str, dict] = {}

    def _season(self, season: int) -> dict:
        if season not in self._seasons:
            rows = fetch_json(f"{SITE}/api/results/SeasonDropDown?id={SERIES_ID}", cache=False)
            self._seasons.update({int(r["Year"]): r for r in rows})
        if season not in self._seasons:
            raise FetchError(f"no IndyCar season {season}")
        return self._seasons[season]

    def _session_details(self, sid: str, cache: bool = True) -> dict:
        if sid not in self._details:
            self._details[sid] = fetch_json(f"{SITE}/api/results/EventsSessionDetails?id={sid}", cache=cache)
        return self._details[sid]

    @staticmethod
    def _report(details: dict, kind: str) -> str | None:
        for r in details.get("SessionReports") or []:
            if r.get("DocumentType") == kind and r.get("Url"):
                return CDN + r["Url"]
        return None

    def calendar(self, season: int) -> list[Event]:
        today = dt.date.today()
        events = []
        for e in self._season(season)["Events"]:
            race = next((s for s in e["Sessions"] if s["SessionName"].strip().lower() == "race"), None)
            if not race:
                continue
            d = self._session_details(race["EventsSessionID"], cache=False)
            raw = (d.get("SessionDate") or "").strip()
            date = ""
            m = re.match(r"/Date\((\d+)", raw)
            if m:
                date = dt.datetime.fromtimestamp(int(m.group(1)) / 1000, dt.timezone.utc).date().isoformat()
            else:
                for fmt in ("%m/%d/%Y", "%Y-%m-%d"):
                    try:
                        date = dt.datetime.strptime(raw.split()[0], fmt).date().isoformat()
                        break
                    except (ValueError, IndexError):
                        continue
            if not d.get("records") or not date or dt.date.fromisoformat(date) >= today:
                continue
            track = e["EventName"]
            chart = self._report(d, "Lap Chart")
            if chart:
                try:
                    import pdfplumber
                    with pdfplumber.open(io.BytesIO(fetch(chart))) as pdf:
                        t = pdf.pages[0].extract_text() or ""
                    mt = re.search(r"Track:\s*(.+?)\s*-?\s*\d+\.\d+\s+mile", t)
                    if mt:
                        track = mt.group(1).strip()
                except Exception:  # noqa: BLE001 - the name is cosmetic
                    pass
            events.append((date, e, race, track))
        events.sort(key=lambda x: x[0])
        out = []
        for rnd, (date, e, race, track) in enumerate(events, start=1):
            out.append(Event(id=f"{rnd:02d}-{slug(e['EventName'])[:40]}", round=rnd, name=e["EventName"], date=date,
                             circuit=Circuit(id=slug(track), name=track),
                             sessions=[SessionRef(f"race|{race['EventsSessionID']}", SessionType.RACE, "Race", date)]))
        return out

    def session(self, season: int, event: Event, ref: SessionRef) -> SessionData:
        sid = ref.id.split("|")[1]
        d = self._session_details(sid)
        results = []
        for r in sorted(d.get("records") or [], key=lambda r: r.get("PositionFinish") or 999):
            if r.get("IsDeleted"):
                continue
            name = r.get("DriverName") or f"{r.get('FirstName', '')} {r.get('LastName', '')}".strip()
            status = _status(r.get("Status"))
            results.append(Result(
                position=r.get("PositionFinish"), number=str(r.get("CarNumber")),
                competitors=[Competitor(id=slug(name), name=name)], team=r.get("TeamName"),
                status=status, grid=r.get("PositionStart"), laps=r.get("LapsComplete"),
                time_s=_clock(r.get("ElapsedTime")) if status == Status.FINISHED else None,
                points=float(r.get("PointsEarned") or 0), status_detail=r.get("Status")))
        laps: list[Lap] = []
        notes, urls = [], [f"{SITE}/results"]
        report = self._report(d, "Section Results")
        if report:
            try:
                _, cars = parse_section_report(fetch(report))
                grid = {r.number: r.grid or 0 for r in results}
                done = {r.number: r.laps for r in results if r.laps}
                for car, rows in cars.items():
                    clock = max(grid.get(car, 1) - 1, 0) * GRID_STAGGER_S
                    for lap, secs, lt, pit in rows:
                        if car in done and lap > done[car]:
                            break        # the slow-down lap after the flag
                        clock += lt
                        laps.append(Lap(number=car, lap=lap, time_s=lt, sectors=secs or None, pit=pit,
                                        elapsed_s=round(clock, 4)))
                urls.append(report)
                notes.append("Laps and sections from the INDYCAR Section Data report; "
                             "the rolling-start stagger on lap 1 is estimated from the grid.")
            except Exception as e:  # noqa: BLE001
                notes.append(f"Section report unreadable: {e}")
        n_sec = None
        if laps:
            lens = sorted(len(l.sectors or []) for l in laps)
            n_sec = lens[len(lens) // 2]
            for l in laps:
                if l.sectors is not None and len(l.sectors) != n_sec:
                    l.sectors = None
        return SessionData(series="indycar", season=season, event_id=event.id, session=ref,
                           results=results, laps=laps, sector_count=n_sec, notes=notes, source_urls=urls)
