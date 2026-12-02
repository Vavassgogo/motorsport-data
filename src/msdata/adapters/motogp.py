"""MotoGP, Moto2 and Moto3 via the public results API behind motogp.com
(api.motogp.pulselive.com, no key), plus lap and sector times read from the
official "Analysis" PDF of each session.
"""
from __future__ import annotations

import datetime as dt
import io
import re

from ..http import FetchError, fetch, fetch_json
from ..schema import (Capabilities, Circuit, Competitor, Event, Lap, Result, SeriesInfo,
                      SessionData, SessionRef, SessionType, Status)
from ..util import parse_clock, slug
from .base import Adapter

API = "https://api.motogp.pulselive.com/motogp/v1"

_CATEGORY_MATCH = {"motogp": "MotoGP", "moto2": "Moto2", "moto3": "Moto3", "motoe": "MotoE"}
_NAMES = {"motogp": "MotoGP", "moto2": "Moto2", "moto3": "Moto3", "motoe": "MotoE"}

# API session type -> (our id, type, label). Practice is skipped: the apps don't use it.
_SESSIONS = {
    "RAC": ("race", SessionType.RACE, "Race"),
    "SPR": ("sprint", SessionType.SPRINT, "Sprint"),
}


def _status(api_status: str, position) -> Status:
    s = (api_status or "").upper()
    if s == "INSTND" and position is not None:
        return Status.FINISHED
    if s in ("DSQ", "DQ", "EXC"):
        return Status.DSQ
    if s in ("DNS", "NOTSTARTED"):
        return Status.DNS
    # "OUTSTND" (out of the standings): the API doesn't say why. In MotoGP the large
    # majority are falls, but it isn't recorded, so stay honest and call it other.
    return Status.DNF_OTHER


class MotoGPAdapter(Adapter):
    publishes_schedule = True
    version = 3   # 3: off-centre columns and standalone '1st 35' headings (2022); 2: 2022-2024 layout
    def __init__(self, series_id: str):
        self.series_id = series_id
        self.info = SeriesInfo(
            id=series_id, name=_NAMES[series_id], vehicle="bike",
            source="motogp.com results API and official timing PDFs",
            capabilities=Capabilities(results=True, grid=True, laps=True, sectors=True),
            # Moto2: single engine and tyre supplier, open chassis. MotoE: one bike for all.
            spec_series=series_id in ("moto2", "motoe"),
            first_season=2022,
        )

    # --- discovery -------------------------------------------------------
    def _season_id(self, season: int) -> str:
        for s in fetch_json(f"{API}/results/seasons", cache=False):
            if s["year"] == season:
                return s["id"]
        raise FetchError(f"no MotoGP season {season}")

    def _category_id(self, event_uuid: str) -> str | None:
        want = _CATEGORY_MATCH[self.series_id]
        for c in fetch_json(f"{API}/results/categories?eventUuid={event_uuid}"):
            if c["name"].replace("™", "").strip() == want:
                return c["id"]
        return None

    def calendar(self, season: int) -> list[Event]:
        sid = self._season_id(season)
        raw = [e for e in fetch_json(f"{API}/results/events?seasonUuid={sid}&isFinished=true", cache=False)
               if not e.get("test")]
        raw.sort(key=lambda e: e["date_start"])
        events = []
        for rnd, e in enumerate(raw, start=1):
            cat = self._category_id(e["id"])
            if cat is None:   # class didn't race at this event
                continue
            sessions = []
            api_sessions = [s for s in fetch_json(f"{API}/results/sessions?eventUuid={e['id']}&categoryUuid={cat}")
                            if s["type"] in _SESSIONS]
            for s in api_sessions:
                sid_, typ, label = _SESSIONS[s["type"]]
                # MotoE runs two races a weekend: race1 / race2.
                if sum(1 for x in api_sessions if x["type"] == s["type"]) > 1 and s.get("number"):
                    sid_, label = f"{sid_}{s['number']}", f"{label} {s['number']}"
                sessions.append(SessionRef(f"{sid_}|{s['id']}", typ, label, s.get("date")))
            if not any(s.type == SessionType.RACE for s in sessions):
                continue
            c = e["circuit"]
            events.append(Event(
                id=f"{rnd:02d}-{slug(e['short_name'] or e['name'])}",
                round=rnd, name=(e["name"] or "").title(), date=e["date_end"][:10],
                circuit=Circuit(id=slug(c["name"]), name=c["name"], locality=c.get("place"),
                                country=e["country"]["name"]),
                sessions=sessions,
            ))
            events[-1].__dict__["_api"] = (e["id"], cat)
        return events

    def upcoming(self, season: int) -> list[dict]:
        today = dt.date.today().isoformat()
        sid = self._season_id(season)
        # The API's isFinished=false filter returns nothing, so take the full list by date.
        allev = sorted((e for e in fetch_json(f"{API}/results/events?seasonUuid={sid}", cache=False)
                        if not e.get("test")), key=lambda e: e["date_start"])
        out = []
        for rnd, e in enumerate(allev, start=1):
            if e["date_end"][:10] < today:
                continue
            out.append({"round": rnd, "name": (e["name"] or "").title(), "date": e["date_end"][:10],
                        "circuit": e["circuit"]["name"], "country": e["country"]["name"],
                        # Sprints are a MotoGP-class format; the small classes race once.
                        "sessions": (["sprint"] if self.series_id == "motogp" else []) + ["race"]})
        return out

    # --- sessions --------------------------------------------------------
    def session(self, season: int, event: Event, ref: SessionRef) -> SessionData:
        public_id, api_id = ref.id.split("|")
        clean_ref = SessionRef(public_id, ref.type, ref.name, ref.start_utc)
        data = fetch_json(f"{API}/results/session/{api_id}/classification?test=false")
        rows = data.get("classification", [])
        winner = None
        results = []
        for r in rows:
            rider = r["rider"]
            pos = r.get("position")
            t = parse_clock(r.get("time"))
            gap = r.get("gap") or {}
            if pos == 1:
                winner = t
            status = _status(r.get("status"), pos)
            results.append(Result(
                position=pos, number=str(rider["number"]),
                competitors=[Competitor(str(rider.get("riders_api_uuid") or rider["id"]), rider["full_name"],
                                        (rider.get("country") or {}).get("iso"))],
                team=(r.get("team") or {}).get("name"),
                constructor=(r.get("constructor") or {}).get("name"),
                status=status, status_detail=r.get("status"),
                laps=r.get("total_laps"), time_s=t,
                gap_s=parse_clock(gap.get("first")) if pos and pos > 1 else (0.0 if pos == 1 else None),
                gap_laps=int(gap["lap"]) if gap.get("lap") and gap["lap"] != "0" and status == Status.FINISHED else None,
                points=r.get("points"),
            ))
        del winner
        urls = [f"{API}/results/session/{api_id}/classification"]
        self._attach_grid(event, ref.type, results)
        laps: list[Lap] = []
        pdf_url = (data.get("files") or {}).get("analysis") or _analysis_url(data.get("file"))
        if pdf_url:
            try:
                laps = parse_analysis_pdf(fetch(pdf_url))
                urls.append(pdf_url)
            except FetchError:
                pass
        return SessionData(series=self.series_id, season=season, event_id=event.id, session=clean_ref,
                           results=results, laps=laps, sector_count=4 if laps else None,
                           source_urls=urls,
                           notes=["Retirement causes are not published by the API; non-finishers are dnf_other."])

    def _attach_grid(self, event: Event, typ: SessionType, results: list[Result]) -> None:
        """Grid from qualifying: Q2 sets 1-12, Q1 positions 3+ fill 13 onwards.
        Grid penalties are not applied (the API doesn't expose the final grid)."""
        api = event.__dict__.get("_api")
        if not api:
            return
        sess = fetch_json(f"{API}/results/sessions?eventUuid={api[0]}&categoryUuid={api[1]}")
        q = {s.get("number"): s["id"] for s in sess if s["type"] == "Q"}
        if 2 not in q:
            return
        order: list[str] = []
        for r in fetch_json(f"{API}/results/session/{q[2]}/classification?test=false").get("classification", []):
            order.append(str(r["rider"]["number"]))
        if 1 in q:
            for r in fetch_json(f"{API}/results/session/{q[1]}/classification?test=false").get("classification", []):
                n = str(r["rider"]["number"])
                if n not in order and (r.get("position") or 0) >= 3:
                    order.append(n)
        grid = {n: i + 1 for i, n in enumerate(order)}
        for r in results:
            r.grid = grid.get(r.number)


def _analysis_url(classification_pdf: str | None) -> str | None:
    if not classification_pdf:
        return None
    return classification_pdf.rsplit("/", 1)[0] + "/Analysis.pdf"


# --- Analysis PDF ---------------------------------------------------------
_TIME = re.compile(r"^\*?(\d+'\d\d\.\d{3}|\d{1,3}\.\d{3})\*?$")
_SPEED = re.compile(r"^\d{2,3}\.\d$")


def _parse_lap_line(text: str):
    """'12 2'06.723 P 27.994 30.612 27.375 40.742 340.6' -> (12, 126.723, [4 sectors], pit, valid).
    Flags ('P' pit lane, '*' cancelled) can sit anywhere after the lap number."""
    tok = text.split()
    # Fragments of the neighbouring column can lead the line ("SPA 3 1'55.012 ...").
    while len(tok) > 2 and not tok[0].isdigit() and (tok[0].isalpha() or re.fullmatch(r"\d*\.\d+", tok[0])):
        tok.pop(0)
    if len(tok) < 2 or not tok[0].isdigit():
        return None
    times, pit, valid = [], False, True
    for t in tok[1:]:
        if t == "P":
            pit = True
        elif t == "*":
            valid = False
        elif _TIME.match(t):
            valid &= "*" not in t
            times.append(t.strip("*"))
        elif t is tok[-1] and re.fullmatch(r"\d{1,3}(\.\d?)?", t):
            pass    # top speed, sometimes cut short by the column split ("20" for 201.3)
        else:
            return None
    if not times:
        return None
    lap_time = parse_clock(times[0])
    secs = [parse_clock(x) for x in times[1:]]
    return int(tok[0]), lap_time, (secs if len(secs) == 4 else None), pit, valid


_RUNS = re.compile(r"^Runs=\d+")
# "1st 93", "93", or (2022-2024 layout) "1st 1 Francesco BAGNAIA DUCATI"
_NUM = re.compile(r"^(?:\d+(?:st|nd|rd|th)|NC|DNF|DNS|DSQ|EXC)?\s*(\d{1,3})(?:\s+[A-Z][A-Za-z'.\- ]*)?$")


# The column split can glue a speed fragment in front: "42.8 3rd 89 Jorge MARTIN DUCATI".
_NUM_IN = re.compile(r"(?:^|\s)(?:\d+(?:st|nd|rd|th)|NC|DNF|DNS|DSQ|EXC)\s+(\d{1,3})\s+[^\W\d]")


# 2022 Moto2/Moto3/MotoE sheets: "1st 35" on a line of its own under the rider's name.
_NUM_ALONE = re.compile(r"^(?:\d+(?:st|nd|rd|th)|NC|DNF|DNS|DSQ|EXC)\s+(\d{1,3})$")


def _split_x(page) -> float:
    """Where the right-hand column starts: the second "Lap Lap Time" header. Some
    sheets put it well off the page centre, which cut riders' rows in two."""
    w = page.width
    try:
        words = page.extract_words()
    except Exception:  # noqa: BLE001
        return w / 2
    rows: dict[int, list[float]] = {}
    for x in words:
        if x["text"] == "Lap":
            rows.setdefault(round(x["top"]), []).append(x["x0"])
    for xs in rows.values():
        xs.sort()
        if len(xs) >= 4:            # "Lap Lap Time ... Lap Lap Time"
            return xs[2] - 2
    return w / 2


def _column_lines(pdf_bytes: bytes, by_header: bool = False) -> list[str]:
    import pdfplumber
    lines: list[str] = []
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for page in pdf.pages:
            w, h = page.width, page.height
            mid = _split_x(page) if by_header else w / 2
            for x0, x1 in ((0, mid), (mid, w)):
                for ln in page.crop((x0, 0, x1, h)).extract_text_lines():
                    lines.append(ln["text"].strip())
    return lines


def parse_analysis_pdf(pdf_bytes: bytes) -> list[Lap]:
    """The PDF flows newspaper-style: left column top to bottom, then the right
    column, then the next page. Each rider block is: name line, 'position number'
    line, team line, 'Runs=...' line, tyre lines, then one line per lap."""
    # Most sheets split at the page centre; some (2022 Moto2/Moto3/MotoE) don't. Read
    # both ways and keep the reading that recovers more laps.
    centre = parse_analysis_lines(_column_lines(pdf_bytes))
    header = parse_analysis_lines(_column_lines(pdf_bytes, by_header=True))
    return header if len(header) > len(centre) else centre


def parse_analysis_lines(lines: list[str]) -> list[Lap]:
    laps: list[Lap] = []
    current: str | None = None
    for i, text in enumerate(lines):
        # 2022-2024 layout: "1st 23 Enea BASTIANINI DUCATI" heads each rider's block.
        head = _NUM_IN.search(text) or _NUM_ALONE.match(text)
        if head and not _parse_lap_line(text):
            current = head.group(1)
            continue
        if _RUNS.match(text):
            if head is None and current is not None and any(_NUM_IN.search(lines[i - k]) for k in range(1, 5) if i - k >= 0):
                continue    # already set from the rider's heading line
            current = None
            for back in range(1, 5):          # the number line sits 1-3 lines above
                m = (_NUM.match(lines[i - back]) or _NUM_IN.search(lines[i - back])) if i - back >= 0 else None
                if m:
                    current = m.group(1)
                    break
            continue
        if current is None:
            continue
        parsed = _parse_lap_line(text)
        if not parsed:
            continue
        lap, t, secs, pit, valid = parsed
        laps.append(Lap(number=current, lap=lap, time_s=t, sectors=secs, pit=pit, valid=valid))
    return laps
