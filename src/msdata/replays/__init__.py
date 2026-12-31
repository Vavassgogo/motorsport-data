"""Makes every race replayable.

`fill` is called for a race whose own source gave no lap timing. It tries, in order:
  1. real lap timing kept elsewhere (the endurance archive, Suzuka's and the ADAC's lap sheets);
  2. an approximate replay from a full classification (grid, laps, times);
  3. an approximate replay from the finishing order alone.
Approximate replays say which parts of them are real (`approx_real`)."""
from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path

from ..schema import Event, SessionData, SessionRef, SessionType
from . import adac, archive, match, sources, suzuka

# Bump to rebuild every session that has no real timing yet.
VERSION = 2

_tables: dict[tuple[str, int], list[match.Table]] = {}
_sheets: dict[tuple[str, int, str], list[adac.Sheet]] = {}


def _season_html(ad, season: int) -> str:
    """The season's Wikipedia article, from the adapter that read the results."""
    from ..adapters.wikipedia import _page_html
    base = getattr(ad, "_used", {}).get(season, ad)
    if not hasattr(base, "_load"):
        base = ad.fallback
    title = base._load(season)[1]["title"]
    page = _page_html(title, season, False)
    return page[1] if page else ""


def tables(ad, series: str, season: int) -> list[match.Table]:
    """Every race classification the series' sources have for a season (read once)."""
    key = (series, season)
    if key not in _tables:
        got: list[match.Table] = []
        try:
            if series in sources._ROUND_LINK:
                got = sources.wiki_rounds(series, season, _season_html(ad, season))
            elif series in OTHER:
                got = OTHER[series](series, season)
        except Exception as e:  # noqa: BLE001 - a missing source only costs detail
            print(f"[{series} {season}] classifications unavailable: {type(e).__name__}: {e}")
        _tables[key] = got
        if got:
            print(f"[{series} {season}] {len(got)} race classifications found")
    return _tables[key]


OTHER = {"btcc": sources.touringcars, "f1-academy": sources.f1academy, "super-formula": sources.superformula,
         "gtwc-europe": sources.gtwc}

# Usual race length where only the finishing order is known: (laps, lap time in seconds).
_USUAL = {"dtm": (38, 95.0), "supercars": (45, 85.0), "super-formula": (37, 95.0), "btcc": (20, 85.0),
          "formula-e": (40, 78.0), "f1-academy": (14, 105.0), "gtwc-europe": (100, 105.0), "wec": (200, 105.0),
          "elms": (130, 105.0), "alms": (120, 118.0)}


# The long races, whose distance the shorter ones at the same circuit say nothing about.
_LONG = {("supercars", "sandown-raceway"): (161, 78.0), ("supercars", "the-bend-motorsport-park"): (102, 125.0),
         ("supercars", "mount-panorama-circuit"): (161, 142.0)}


def _grids(series: str, season: int) -> list[match.Table]:
    key = (f"{series} grid", season)
    if key not in _tables:
        try:
            _tables[key] = sources.speedsport(series, season) if series in sources._SPEEDSPORT else []
        except Exception as e:  # noqa: BLE001
            print(f"[{series} {season}] starting grids unavailable: {type(e).__name__}: {e}")
            _tables[key] = []
    return _tables[key]


def _usual(series: str, out: Path | None, season: int, event: Event) -> tuple[int, float, str]:
    """The distance raced at this circuit in another round or season, if known."""
    def heats(sessions) -> int:
        return sum(1 for x in sessions if str(getattr(x, "type", None) or x["type"]).split(".")[-1].lower() in ("race", "sprint"))
    if out is not None:
        for y in sorted({season, *range(season + 1, season + 4), *range(season - 1, season - 4, -1)}, key=lambda y: abs(y - season)):
            try:
                cal = json.loads((out / series / str(y) / "calendar.json").read_text())
            except (OSError, ValueError):
                continue
            for e in cal.get("events", []):
                if e["circuit"]["name"] != event.circuit.name or \
                        (heats(e.get("sessions", [])) == 1) != (heats(event.sessions) == 1):
                    continue
                for s in e.get("sessions", []):
                    try:
                        d = json.loads((out / series / str(y) / e["id"] / f"{s['id']}.json").read_text())
                    except (OSError, ValueError):
                        continue
                    if not d.get("laps") or "gaps" not in d.get("approx_real", ["gaps"]):
                        continue
                    n = max(lp["lap"] for lp in d["laps"])
                    t = min((lp["elapsed_s"] for lp in d["laps"] if lp["lap"] == n and lp.get("elapsed_s")), default=None)
                    if t and n > 3:
                        return n, t / n, f"it is taken from the {y} race at the same circuit"
    long = _LONG.get((series, event.circuit.id)) if heats(event.sessions) == 1 else None
    laps, lap_s = long or _USUAL.get(series, (30, 95.0))
    return laps, lap_s, "a usual distance for the series is used"


def fill(ad, season: int, event: Event, ref: SessionRef, data: SessionData, out: Path | None = None) -> None:
    """Give a race its laps. Never raises: a race without a replay is still published."""
    if ref.type not in (SessionType.RACE, SessionType.SPRINT) or (data.laps and not data.approximate) or not data.results:
        return
    series = data.series
    try:
        if series in archive.SERIES and archive.fill(data, event.date):
            return
        if series in ("super-formula", "dtm") and _lap_sheets(data, season, event):
            return
    except Exception as e:  # noqa: BLE001
        print(f"[{series} {season} {event.id}] lap archive failed: {type(e).__name__}: {e}")
    if data.laps:                       # the adapter already built an approximation
        return
    try:
        found = match.best(data.results, tables(ad, series, season))
        if not found or sum(1 for r in found.rows if r.grid) < 0.6 * len(found.rows):
            match.apply_grid(data, _grids(series, season))
        if found and match.apply(data, found):
            return
    except Exception as e:  # noqa: BLE001
        print(f"[{series} {season} {event.id}] classification failed: {type(e).__name__}: {e}")
    laps, lap_s, where = _usual(series, out, season, event)
    match.apply_order(data, laps, lap_s, where)


def _lap_sheets(data: SessionData, season: int, event: Event) -> bool:
    """Real timing from the lap sheets of the circuit or the organiser."""
    key = (data.series, season, event.date)
    if data.series == "super-formula":
        if "suzuka" not in f"{event.circuit.name} {event.name}".lower():
            return False
        credit, sectors = "the race's lap sheet, published by Suzuka Circuit.", 4
    else:
        credit, sectors = "the race's timing sheets, published by the ADAC.", 3
    if key not in _sheets:
        _sheets[key] = [adac.Sheet(*x) for x in suzuka.races(season, event.date)] if sectors == 4 else \
            adac.races(season, event.date)
    cars = {r.number for r in data.results}
    race = re.search(r"\d+$", data.session.id.split("|")[0])
    top, pick = 0.5, None
    for sheet in _sheets[key]:
        end: dict[str, tuple[int, float]] = {}
        for lp in sheet.laps:
            end[lp.number] = max(end.get(lp.number, (0, 0.0)), (lp.lap, lp.elapsed_s))
        # A sheet that says which race of the meeting it is needs no order to tell: penalties
        # given after the race can move half the field.
        if sheet.race is not None and race is not None:
            ran = set(end) | {r.number for r in sheet.rows}
            fit = 1.0 if sheet.race == int(race.group()) and len(ran & cars) >= 0.7 * len(cars) else 0.0
        else:
            order = sorted((n for n in end if n in cars), key=lambda n: (-end[n][0], end[n][1]))
            fit = match.score(data.results, [match.Row(number=n, laps=end[n][0]) for n in order])
        if fit >= top:
            top, pick = fit, (sheet, end)
    if not pick:
        return False
    sheet, end = pick
    if not sheet.laps:
        return match.apply(data, match.Table(sheet.url, "", sheet.rows, f"Result: {credit}"))
    data.laps = [replace(lp) for lp in sheet.laps if lp.number in cars]
    data.sector_count, data.approximate, data.approx_real = sectors, None, None
    for r in data.results:
        if r.number in end:
            r.laps, r.time_s = end[r.number]
        r.grid = sheet.grid.get(r.number, r.grid)
    data.source_urls = list(data.source_urls or []) + [sheet.url]
    data.notes = list(data.notes or []) + [f"Lap timing: {credit}"]
    return True
