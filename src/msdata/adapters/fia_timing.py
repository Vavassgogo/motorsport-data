"""Lap and sector timing for FIA Formula 2 and Formula 3, from the FIA's published
"Sector Analysis" PDFs (fia.com documents, one per race).

Results still come from Wikipedia; this adds the laps. The documents are named
after the Formula 1 weekend they support:

    {year}_{f1 round:02d}_{country}_{f2|f3}_r{1|2}_timing_{sprint|feature}racesectoranalysis_v01.pdf

so each event is matched to the F1 round on the same weekend (Jolpica schedule).
Every row gives the three sector times and the lap time; lap 1 has no first
sector and ends with the time of day instead, so lap 1 is rebuilt from the
crossing times (to the second) and the race start is estimated from them.
"""
from __future__ import annotations

import datetime as dt
import io
import re

from ..http import FetchError, fetch, fetch_json
from ..schema import Lap, SessionData, SessionRef, SessionType, Event
from ..util import parse_clock
from .base import Adapter

BASES = ("https://www.fia.com/sites/default/files", "https://api.fia.com/sites/default/files")
COUNTRY = {
    "Australia": ["aus"], "China": ["chn"], "Japan": ["jpn"], "Bahrain": ["brn", "bhr"],
    "Saudi Arabia": ["ksa", "sau"], "USA": ["usa"], "United States": ["usa"], "Italy": ["ita"],
    "Monaco": ["mon", "mco"], "Spain": ["esp"], "Canada": ["can"], "Austria": ["aut"], "UK": ["gbr"],
    "United Kingdom": ["gbr"], "Belgium": ["bel"], "Hungary": ["hun"], "Netherlands": ["ned", "nld"],
    "Azerbaijan": ["aze"], "Singapore": ["sgp"], "Mexico": ["mex"], "Brazil": ["bra"], "Qatar": ["qat"],
    "UAE": ["uae", "are"], "United Arab Emirates": ["uae", "are"], "Portugal": ["por"],
}
_THREE = re.compile(r"^(?:\d+:)?\d{1,2}\.\d{3}$")
_CLOCK = re.compile(r"^\d{1,2}:\d{1,2}:\d{2}$")   # "9:9:05" happens (Spa 2025)
_HEAD = re.compile(r"(\d{1,2})\s+([A-Z][^\d]*?[A-Z]{2,}[A-Z' -]*)(?=\s+\d{1,2}\s+[A-Z]|$)")


def _f1_weekends(season: int) -> list[dict]:
    data = fetch_json(f"https://api.jolpi.ca/ergast/f1/{season}.json?limit=100")
    return data["MRData"]["RaceTable"]["Races"]


def candidate_urls(season: int, event_date: str, series: str, session_id: str,
                   weekends: list[dict]) -> list[str]:
    """Document URLs to try for one F2/F3 race, nearest F1 weekend first."""
    try:
        day = dt.date.fromisoformat(event_date)
    except ValueError:
        return []
    near = sorted(weekends, key=lambda r: abs((dt.date.fromisoformat(r["date"]) - day).days))
    near = [r for r in near if abs((dt.date.fromisoformat(r["date"]) - day).days) <= 3][:1]
    kind = "sprint" if session_id == "sprint" else "feature"
    num = 1 if kind == "sprint" else 2
    out = []
    for r in near:
        for cc in COUNTRY.get(r["Circuit"]["Location"]["country"], [r["Circuit"]["Location"]["country"][:3].lower()]):
            for v in ("v01", "v02"):
                name = f"{season}_{int(r['round']):02d}_{cc}_{series}_r{num}_timing_{kind}racesectoranalysis_{v}.pdf"
                out += [f"{b}/{name}" for b in BASES]
    return out


def _split_halves(page) -> list[str]:
    """The analysis prints two drivers side by side: read each half as its own text."""
    mid = page.width / 2
    halves = []
    for box in ((0, 0, mid, page.height), (mid, 0, page.width, page.height)):
        halves.append(page.crop(box).extract_text() or "")
    return halves


def parse_sector_analysis(pdf_bytes: bytes) -> dict[str, dict]:
    """car number -> {"name": str, "laps": [(lap, s1, s2, s3, lap_time or None, clock or None, pit)]}."""
    import pdfplumber
    cars: dict[str, dict] = {}
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for page in pdf.pages:
            for text in _split_halves(page):
                current = None
                for line in text.splitlines():
                    line = line.strip()
                    m = re.match(r"^(\d{1,2})\s+([A-Z][a-zA-Z.'\- ]*?\s[A-Z][A-Z'\- ]+)$", line)
                    if m:
                        current = m.group(1)
                        cars.setdefault(current, {"name": m.group(2).strip(), "laps": []})
                        continue
                    if current is None:
                        continue
                    toks = line.split()
                    if not toks or not re.fullmatch(r"\d{1,3}P?", toks[0]):
                        continue
                    lap, pit = int(toks[0].rstrip("P")), toks[0].endswith("P")
                    rest = toks[1:]
                    if not rest:
                        continue
                    clock = rest[-1] if _CLOCK.match(rest[-1]) else None
                    lap_time = None
                    timed = [t for t in rest if _THREE.match(t)]
                    if clock is None and timed and (":" in rest[-1] or _THREE.match(rest[-1])):
                        lap_time = parse_clock(rest[-1])
                        timed = timed[:-1]
                    secs = [parse_clock(t) for t in timed]
                    if lap == 1 and len(secs) == 2:
                        secs = [None] + secs
                    while len(secs) < 3:
                        secs.append(None)
                    cars[current]["laps"].append((lap, *secs[:3], lap_time, clock, pit))
    return cars


def to_laps(cars: dict[str, dict]) -> list[Lap]:
    """Rebuild race time from lap 1's crossing clock and the lap times after it."""
    def secs_of(clock: str) -> float:
        h, m, s = (int(x) for x in clock.split(":"))
        return h * 3600 + m * 60 + s

    firsts = {}
    for num, c in cars.items():
        l1 = next((r for r in c["laps"] if r[0] == 1 and r[5]), None)
        if l1:
            firsts[num] = (secs_of(l1[5]), (l1[2] or 0) + (l1[3] or 0))
    if not firsts:
        return []
    lap2 = sorted(r[1] for c in cars.values() for r in c["laps"] if r[0] == 2 and r[1])
    s1 = lap2[len(lap2) // 2] if lap2 else 30.0
    # Start = earliest crossing minus the leader's lap: its sectors 2-3 plus a standing-start first sector.
    start = min(t - (s23 + s1 * 1.15) for t, s23 in firsts.values())
    out: list[Lap] = []
    for num, c in cars.items():
        if num not in firsts:
            continue
        elapsed = firsts[num][0] - start
        rows = sorted(c["laps"])
        for lap, a, b, cc, lt, clock, pit in rows:
            if lap == 1:
                t = elapsed
            else:
                if lt is None:
                    break
                t = lt
                elapsed += lt
            sectors = [a, b, cc] if lap > 1 else None
            out.append(Lap(number=num, lap=lap, time_s=round(t, 3), sectors=sectors, pit=pit,
                           elapsed_s=round(elapsed, 3)))
    return out


class FiaTimingAdapter(Adapter):
    """Wikipedia results for F2/F3 plus laps from the FIA sector analysis PDFs."""

    def __init__(self, base: Adapter, series: str):
        self.base, self.series = base, series
        self.info = base.info
        self.info.capabilities.laps = True
        self.info.capabilities.sectors = True
        self.version = base.version + 2   # +2: lap-1 clocks like "9:9:05"
        self._weekends: dict[int, list[dict]] = {}

    def calendar(self, season: int) -> list[Event]:
        return self.base.calendar(season)

    def upcoming(self, season: int) -> list[dict]:
        return self.base.upcoming(season)

    def session(self, season: int, event: Event, ref: SessionRef) -> SessionData:
        data = self.base.session(season, event, ref)
        if ref.type not in (SessionType.RACE, SessionType.SPRINT) or not event.date:
            return data
        try:
            if season not in self._weekends:
                self._weekends[season] = _f1_weekends(season)
            for url in candidate_urls(season, event.date, self.series, ref.id, self._weekends[season]):
                try:
                    pdf = fetch(url)
                except FetchError:
                    continue
                if not pdf.startswith(b"%PDF"):
                    continue
                cars = parse_sector_analysis(pdf)
                known = {r.number for r in data.results}
                laps = [lp for lp in to_laps(cars) if lp.number in known]
                if laps:
                    data.laps, data.sector_count = laps, 3
                    data.source_urls = list(data.source_urls or []) + [url]
                    data.notes = list(data.notes or []) + [
                        "Laps from the FIA sector analysis. Lap 1 is rebuilt from crossing times "
                        "to the nearest second; the race start is estimated."]
                break
        except Exception as e:  # noqa: BLE001 - results stand on their own
            print(f"[{self.series} {season} {event.id}] FIA timing unavailable: {e}")
        return data
