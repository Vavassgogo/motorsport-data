"""DTM: the ADAC, which runs the series since 2023, puts each race's timing sheets on its
press portal: lap chart, pit stops, every lap with its sectors, and the starting grid."""
from __future__ import annotations

import datetime as dt
import html
import io
import re
from dataclasses import dataclass, field

from ..http import FetchError, fetch
from ..schema import Lap
from ..util import parse_clock
from .match import Row

BASE = "https://media.adac-motorsport.de/"
_ROOT = "2614,,2694"                                     # DTM > results
_DATE = re.compile(r"(\d\d)\.(\d\d)\.(\d{4})\s*-\s*DTM")
_CAR = re.compile(r"^(\d+) .*theoretical best time", re.I)
_LAP = re.compile(r"(?<!\S)(\d{1,3}) \d ((?:\d{1,2}:){0,2}\d{2}\.\d{3})(?!\S)")       # lap, driver, time
_IN = re.compile(r"^(\d+) .*?\d\d:\d\d:\d\d\.\d{3} (?:\d+:)?\d+:\d\d\.\d{3} (\d+)\b")


@dataclass
class Sheet:
    laps: list[Lap]
    url: str
    grid: dict[str, int] = field(default_factory=dict)
    race: int | None = None          # which race of the meeting, where the sheet says so
    rows: list[Row] = field(default_factory=list)       # the classification, where there are no laps


def _dirs(page: str, parent: str) -> dict[str, str]:
    found = re.findall(r'href="\./index\.php\?ID_dir=(' + re.escape(parent) + r',,\d+)"[^>]*>(.*?)</a>', page, re.S)
    return {d: re.sub(r"<[^>]+>|\s+", " ", html.unescape(n)).strip() for d, n in found}


def _index(d: str) -> str:
    return fetch(BASE + "index.php?ID_dir=" + d, cache=False).decode("utf-8", "replace")


def documents(page: str) -> list[tuple[dt.date, str, str]]:
    """(date, title, address) of every document of an event page."""
    out = []
    parts = re.split(r'href="\./(dl\.php\?[^"]+)"', page)
    for text, link in zip(parts[0::2], parts[1::2]):
        text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]*>?", " ", text)))
        when = list(_DATE.finditer(text))
        if when:
            d, m, y = map(int, when[-1].groups())
            out.append((dt.date(y, m, d), text[when[-1].end():].strip(), html.unescape(link)))
    return out


def _race_no(title: str) -> int | None:
    m = re.search(r"Rennen (\d)|(\d)\. Rennen", title)
    return int(m.group(1) or m.group(2)) if m else None


def parse(lines: list[str]) -> list[Lap]:
    """Laps from the "Sector List" pages, printed in two columns, one block for each car."""
    pits: set[tuple[str, int]] = set()
    laps: dict[tuple[str, int], tuple[float, list | None]] = {}
    number, part = None, ""
    for line in lines:
        line = line.strip()
        if re.match(r"(Lap Chart|Pit Stops?|Sector List|Top ?Speeds?)\b", line, re.I):
            part, number = line.lower(), None
            continue
        if part.startswith("pit"):
            m = _IN.match(line)
            if m:
                pits.add((m.group(1), int(m.group(2))))
            continue
        if not part.startswith("sector"):
            continue
        m = _CAR.match(line)
        if m:
            number = m.group(1)
            continue
        if not number:
            continue
        starts = list(_LAP.finditer(line))
        for i, m in enumerate(starts):
            t = round(parse_clock(m.group(2)), 3)
            rest = line[m.end():starts[i + 1].start() if i + 1 < len(starts) else None]
            secs = [round(parse_clock(x), 3) for x in re.findall(r"(?:\d+:)?\d+\.\d{3}", rest)]      # speeds stand between
            whole = len(secs) == 3 and abs(sum(secs) - t) < 0.01
            laps[(number, int(m.group(1)))] = (t, secs if whole else None)
    out: list[Lap] = []
    for car in dict.fromkeys(n for n, _ in laps):
        at, n = 0.0, 1
        while (car, n) in laps:                          # a gap in the list ends the car's race
            t, secs = laps[(car, n)]
            at = round(at + t, 3)
            out.append(Lap(number=car, lap=n, time_s=t, elapsed_s=at, sectors=secs, pit=(car, n) in pits))
            n += 1
    return out


def grid(pages: list[list[dict]]) -> dict[str, int]:
    """Car -> grid place. The sheet draws the grid: a car either side of each row number,
    pole position on the side that says so."""
    out: dict[str, int] = {}
    for words in pages:
        pole = next((w for w in words if w["text"] == "POLE"), None)
        if pole is None:
            continue
        cars = [w for w in words if w["text"].isdigit() and w["top"] > pole["top"]]

        def column(w: dict) -> list[dict]:
            """The row numbers 1, 2, 3... below each other, starting at `w`."""
            found = [w]
            for v in sorted(cars, key=lambda v: v["top"]):
                if v["text"] == str(len(found) + 1) and v["top"] > found[-1]["top"] and \
                        abs(v["x0"] + v["x1"] - w["x0"] - w["x1"]) < 6:
                    found.append(v)
            return found
        rows = max((column(w) for w in cars if w["text"] == "1"), key=len, default=[])
        if len(rows) < 3:
            continue
        for i, mid in enumerate(rows):
            line = [v for v in cars if abs(v["top"] - mid["top"]) < 4 and v is not mid]
            left = min((v for v in line if v["x1"] < mid["x0"]), key=lambda v: v["x0"], default=None)
            right = min((v for v in line if v["x0"] > mid["x1"]), key=lambda v: v["x0"], default=None)
            first, second = (right, left) if pole["x0"] > mid["x0"] else (left, right)
            for place, w in ((2 * i + 1, first), (2 * i + 2, second)):
                if w is not None:
                    out.setdefault(w["text"], place)
    return out


def results(lines: list[str], start: dict[str, int]) -> list[Row]:
    """The result list: "2 63 Franck Perera ... 69 1:01:37.899 2.272 21 49.941"; cars that
    did not finish follow without a position."""
    rows: list[Row] = []
    seen: set[str] = set()
    for line in lines:
        m = re.match(r"^(?:(\d{1,2}) )?(\d{1,3}) [^\W\d].*? (\d{1,3}) ((?:\d+:)?\d{1,2}:\d\d\.\d{3})(?: |$)", line.strip())
        if not m or m.group(2) in seen:
            continue
        seen.add(m.group(2))
        rows.append(Row(number=m.group(2), pos=int(m.group(1)) if m.group(1) else None, laps=int(m.group(3)),
                        time_s=parse_clock(m.group(4)), grid=start.get(m.group(2)), finished=bool(m.group(1))))
    return rows


def _text(pdf: bytes) -> list[str]:
    import pdfplumber
    with pdfplumber.open(io.BytesIO(pdf)) as doc:
        return [ln for p in doc.pages for ln in (p.extract_text() or "").splitlines()]


def _meeting(season: int, date: str) -> list[tuple[dt.date, str, str]]:
    """The documents of the meeting around `date`."""
    if season < 2023:
        return []
    day = dt.date.fromisoformat(date)
    year = next((d for d, name in _dirs(_index(_ROOT), _ROOT).items() if name == str(season)), None)
    if year is None:
        return []
    out = []
    for d, name in _dirs(_index(year), year).items():
        if "classic" in name.lower() or "test" in name.lower():
            continue
        docs = documents(_index(d))
        # The sheets carry the date they were put online: race day, or a little after.
        if any(abs((when - day).days) <= 3 for when, _, _ in docs):
            out += docs
    return out


def races(season: int, date: str) -> list[Sheet]:
    """The timing of each race of the meeting around `date`."""
    import pdfplumber
    docs = _meeting(season, date)
    out = []
    for no in sorted({_race_no(t) for _, t, _ in docs} - {None}):
        mine = [(t.lower(), link) for _, t, link in docs if _race_no(t) == no]

        def first(*starts: str) -> bytes | None:
            """The newest document of a kind (amended lists come first)."""
            for title, link in mine:
                if title.startswith(starts):
                    pdf = fetch(BASE + link)
                    if pdf.startswith(b"%PDF"):
                        return pdf
            return None
        start: dict[str, int] = {}
        try:
            pdf = first("startaufstel")
            if pdf:
                with pdfplumber.open(io.BytesIO(pdf)) as doc:
                    start = grid([p.extract_words() for p in doc.pages])
        except (FetchError, ValueError):
            pass
        for title, link in mine:
            if "lapchart" in title:
                laps = parse(_text(fetch(BASE + link)))
                if laps:
                    out.append(Sheet(laps, BASE + link, start, no))
                    break
        else:                                            # a lap chart without the lap times
            pdf = first(f"{no}. rennen", f"rennen {no}")
            rows = results(_text(pdf), start) if pdf else []
            link = next((link for t, link in mine if t.startswith((f"{no}. rennen", f"rennen {no}"))), "")
            if rows:
                out.append(Sheet([], BASE + link, start, no, rows))
    return out
