"""Super Formula at Suzuka: the circuit publishes the lap sheet of every race as a PDF
("個別ラップ表": each car's race time and lap time, lap by lap, with sectors)."""
from __future__ import annotations

import datetime as dt
import io
import re

from ..http import FetchError, fetch
from ..schema import Lap
from ..util import parse_clock

BASE = "https://www.suzukacircuit.jp/result_s/{y}/superformula/"
_CAR = re.compile(r"^No\s+(\d+)\b")
_PASS = re.compile(r"^(\d+)\.\s+((?:\d+:)?\d+'\d+\.\d+|\d+\.\d+)\s*(Pit)?", re.I)
_SECT = re.compile(r"(?:(\d+'\d+\.\d+)\s+\(\d+\)\s+)?((?:\d+')?\d+\.\d{3})\s+((?:\d+')?\d+\.\d{3})\s+((?:\d+')?\d+\.\d{3})"
                   r"\s+((?:\d+')?\d+\.\d{3})\s+\d+\.\d{3}\s*$")


def _t(x: str | None) -> float | None:
    return parse_clock(x.replace("'", ":")) if x else None


def parse(lines: list[str]) -> list[Lap]:
    """The race time at the end of lap n is on the line "n. 5'05.145"; the line above it
    holds that lap's time and sectors."""
    laps: list[Lap] = []
    number, prev, secs = None, 0.0, None
    seen: set[tuple[str, int]] = set()
    for line in lines:
        line = line.strip()
        m = _CAR.match(line)
        if m:
            if m.group(1) != number:
                number, prev = m.group(1), 0.0
            secs = None
            continue
        m = _PASS.match(line)
        if m and number:
            n, end = int(m.group(1)), _t(m.group(2))
            if end is None or (number, n) in seen:
                continue
            if n == 1:
                prev = 0.0
            if end > prev:
                seen.add((number, n))
                ok = secs is not None and (n == 1 or abs(sum(secs) - (end - prev)) < 0.5)
                laps.append(Lap(number=number, lap=n, time_s=round(end - prev, 3), elapsed_s=end,
                                sectors=secs if ok else None, pit=bool(m.group(3))))
                prev = end
            secs = None
            continue
        m = _SECT.search(line)
        if m:
            vals = [_t(m.group(i)) for i in range(2, 6)]
            secs = vals if all(v is not None for v in vals) else None
    return laps


def races(season: int, date: str, days: int = 3) -> list[tuple[list[Lap], str]]:
    """Every race sheet of the meeting whose last day is `date`. A day can hold two races
    ("1123_superformula_f_rd10_...", "..._rd12_..."): the caller tells them apart."""
    import pdfplumber
    base = BASE.format(y=season)
    try:
        page = fetch(base).decode("utf-8", "replace")
    except FetchError:
        return []
    last = dt.date.fromisoformat(date)
    out = []
    for back in range(days):
        day = last - dt.timedelta(days=back)
        for name in dict.fromkeys(re.findall(rf'href="({day:%m%d}_superformula_f(?:_rd\d+)?_laptimechart\.pdf)"', page)):
            try:
                pdf = fetch(base + name)
            except FetchError:
                continue
            if not pdf.startswith(b"%PDF"):
                continue
            with pdfplumber.open(io.BytesIO(pdf)) as doc:
                found = parse([ln for p in doc.pages for ln in (p.extract_text() or "").splitlines()])
            if found:
                out.append((found, base + name))
    return out
