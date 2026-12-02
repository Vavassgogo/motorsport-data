"""Formula 1 via Jolpica-F1 (the Ergast successor). Free, no key.

Car positions (x/y) are not stored here: the replay app streams them from
OpenF1/FastF1 itself, because they are far too large for a static file per race.
"""
from __future__ import annotations

import datetime as dt

from ..http import fetch_json
from ..schema import (Capabilities, Circuit, Competitor, Event, Lap, Result, SeriesInfo,
                      SessionData, SessionRef, SessionType, Status)
from ..util import parse_clock, slug
from .base import Adapter

BASE = "https://api.jolpi.ca/ergast/f1"
PAGE = 100

# Jolpica statuses that are clearly mechanical; anything else non-finishing and
# not an accident is DNF_OTHER. Since 2024 Jolpica often reports only "Retired".
_MECHANICAL = {
    "engine", "gearbox", "transmission", "clutch", "hydraulics", "electrical", "brakes",
    "suspension", "power unit", "power loss", "ers", "turbo", "oil leak", "water leak",
    "fuel pressure", "fuel system", "overheating", "mechanical", "wheel", "driveshaft",
    "exhaust", "battery", "electronics", "water pressure", "oil pressure", "radiator",
    "throttle", "steering", "differential", "vibrations", "cooling system", "spark plugs",
    "fuel pump", "pneumatics", "halfshaft", "technical", "undertray", "front wing",
    "rear wing", "puncture", "tyre",
}
_ACCIDENT = {"accident", "collision", "collision damage", "spun off", "damage", "debris"}


def classify_status(text: str) -> Status:
    s = text.strip().lower()
    if s == "finished" or s.startswith("+") or s == "lapped":
        return Status.FINISHED
    if s in ("disqualified", "excluded"):
        return Status.DSQ
    if s in ("did not start", "withdrew", "not classified dns"):
        return Status.DNS
    if s in ("did not qualify", "did not prequalify"):
        return Status.DNQ
    if s in _ACCIDENT:
        return Status.DNF_ACCIDENT
    if s in _MECHANICAL:
        return Status.DNF_MECHANICAL
    return Status.DNF_OTHER


def _paged(path: str, key: str) -> list[dict]:
    """Collect every race object across Jolpica's paginated responses, merging
    the per-race lists (results/laps) that get split across pages."""
    races: dict[tuple[str, str], dict] = {}
    offset = 0
    while True:
        data = fetch_json(f"{BASE}/{path}.json?limit={PAGE}&offset={offset}")["MRData"]
        for race in data["RaceTable"]["Races"]:
            k = (race["season"], race["round"])
            if k not in races:
                races[k] = race
            else:
                races[k].setdefault(key, []).extend(race.get(key, []))
        offset += PAGE
        if offset >= int(data["total"]):
            break
    return list(races.values())


OPENF1 = "https://api.openf1.org/v1"


def openf1_laps(season: int, date: str, session_name: str) -> list[Lap]:
    """Every lap of one session from OpenF1 (2023 onwards), for sessions Jolpica has no
    laps for (sprints). Race time runs from the first car's lap-1 start; a lap is the
    in-lap (pit) when the next one is an out-lap; positions follow race time."""
    try:
        sessions = fetch_json(f"{OPENF1}/sessions?year={season}&session_name={session_name}")
    except Exception:  # noqa: BLE001 - laps are extra
        return []
    try:
        day = dt.date.fromisoformat(date)
    except (TypeError, ValueError):
        return []
    match = [x for x in sessions if abs((dt.date.fromisoformat(x["date_start"][:10]) - day).days) <= 2]
    if not match:
        return []
    rows = fetch_json(f"{OPENF1}/laps?session_key={match[0]['session_key']}")
    ts = lambda x: dt.datetime.fromisoformat(x).timestamp()
    starts = [ts(r["date_start"]) for r in rows if r["lap_number"] == 1 and r.get("date_start")]
    if not starts:
        return []
    t0 = min(starts)
    by_car: dict[int, dict[int, dict]] = {}
    for r in rows:
        by_car.setdefault(r["driver_number"], {})[r["lap_number"]] = r
    laps: list[Lap] = []
    for car, ls in by_car.items():
        for n in sorted(ls):
            r = ls[n]
            if not r.get("date_start") or not r.get("lap_duration"):
                break   # no timing (retired, or a red flag): stop this car here
            end = ts(r["date_start"]) + r["lap_duration"]
            secs = [r.get(f"duration_sector_{k}") for k in (1, 2, 3)]
            laps.append(Lap(number=str(car), lap=n, time_s=round(r["lap_duration"], 3),
                            sectors=secs if all(x is not None for x in secs) else None,
                            pit=bool(ls.get(n + 1, {}).get("is_pit_out_lap")),
                            elapsed_s=round(end - t0, 3)))
    for n in {lp.lap for lp in laps}:
        same = sorted((lp for lp in laps if lp.lap == n), key=lambda lp: lp.elapsed_s)
        for k, lp in enumerate(same, start=1):
            lp.position = k
    return laps


def fia_sprint_laps(season: int, event: Event) -> tuple[list[Lap], str | None]:
    """2021-22 sprints, before OpenF1: the FIA's sprint history chart, or its lap
    analysis where no chart was published (lap times only)."""
    from ..http import FetchError, fetch
    from .fia_timing import (BASES, COUNTRY, laps_from_history, laps_from_lap_analysis, parse_history_chart,
                             parse_lap_analysis)
    country = (event.circuit.country if event.circuit else None) or ""
    docs = [("sprinthistorychart", parse_history_chart, laps_from_history),
            ("sprintlapanalysis", parse_lap_analysis, laps_from_lap_analysis),
            ("sprintqualifyinghistorychart", parse_history_chart, laps_from_history),
            ("sprintqualifyinglapanalysis", parse_lap_analysis, laps_from_lap_analysis)]
    for doc, parse, build in docs:
        for cc in COUNTRY.get(country, [country[:3].lower()]):
            for code in ("s0", "q0"):
                for v in ("v01", "v02"):
                    for base in BASES:
                        url = f"{base}/{season}_{int(event.round):02d}_{cc}_f1_{code}_timing_{doc}_{v}.pdf"
                        try:
                            pdf = fetch(url)
                        except FetchError:
                            continue
                        if pdf.startswith(b"%PDF"):
                            laps = build(parse(pdf))
                            if laps:
                                return laps, url
    return [], None


TRACING = "https://raw.githubusercontent.com/TracingInsights-Archive"


def tracing_laps(season: int, event_name: str, session_names: tuple[str, ...]) -> tuple[list[Lap], str | None]:
    """Laps from the TracingInsights archive (MIT, github.com/TracingInsights-Archive):
    one laptimes.json per driver with lap, sector and session-clock times. Used where
    neither OpenF1 nor the FIA has the session (the 2021 sprints)."""
    import urllib.parse
    from ..http import FetchError
    for name in session_names:
        base = f"{TRACING}/{season}/main/{urllib.parse.quote(event_name)}/{urllib.parse.quote(name)}"
        try:
            drivers = fetch_json(f"{base}/drivers.json")["drivers"]
        except (FetchError, ValueError, KeyError):
            continue
        num = lambda v: None if v in (None, "None") else float(v)
        per_car = {}
        for d in drivers:
            try:
                per_car[str(d["dn"])] = fetch_json(f"{base}/{d['driver']}/laptimes.json")
            except (FetchError, ValueError):
                continue
        starts = [num(t["lST"][0]) for t in per_car.values() if t.get("lap") and t["lap"][0] == 1 and num(t["lST"][0])]
        if not starts:
            continue
        t0 = min(starts)
        laps: list[Lap] = []
        for car, t in per_car.items():
            for i, n in enumerate(t["lap"]):
                end, begin = num(t["sesT"][i]), num(t["lST"][i])
                lap_time = num(t["time"][i]) or (end - begin if end and begin else None)
                if lap_time is None or end is None:
                    break
                secs = [num(t[k][i]) for k in ("s1", "s2", "s3")]
                pos = num(t["pos"][i])
                laps.append(Lap(number=car, lap=int(n), time_s=round(lap_time, 3),
                                sectors=secs if all(x is not None for x in secs) else None,
                                position=int(pos) if pos else None,
                                pit=num(t["pin"][i]) is not None, elapsed_s=round(end - t0, 3)))
        if laps:
            return laps, base
    return [], None


def num_of(results: list[Result]) -> set[str]:
    return {r.number for r in results}


class F1Adapter(Adapter):
    version = 4   # 4: 2021 sprints from TracingInsights; 3: 2021-22 sprints from FIA sheets; 2: OpenF1 sprint laps
    publishes_schedule = True
    full_history = True   # every season from first_season, not only the last five
    info = SeriesInfo(
        id="f1", name="Formula 1", vehicle="car",
        source="Jolpica-F1 (api.jolpi.ca), OpenF1",
        capabilities=Capabilities(results=True, grid=True, laps=True, positions=True),
        first_season=2018,
    )

    def calendar(self, season: int) -> list[Event]:
        today = dt.date.today()
        events = []
        for race in _paged(str(season), "Races"):
            date = race["date"]
            if dt.date.fromisoformat(date) >= today:
                continue
            c = race["Circuit"]
            loc = c["Location"]
            sessions = [SessionRef("race", SessionType.RACE, "Race",
                                   f"{date}T{race.get('time', '00:00:00Z')}")]
            if "Sprint" in race:
                sessions.append(SessionRef("sprint", SessionType.SPRINT, "Sprint",
                                           f"{race['Sprint']['date']}T{race['Sprint'].get('time', '')}"))
            sessions.append(SessionRef("qualifying", SessionType.QUALIFYING, "Qualifying"))
            rnd = int(race["round"])
            events.append(Event(
                id=f"{rnd:02d}-{slug(race['raceName'].replace(' Grand Prix', ''))}",
                round=rnd, name=race["raceName"], date=date,
                circuit=Circuit(id=c["circuitId"], name=c["circuitName"], locality=loc["locality"],
                                country=loc["country"], lat=float(loc["lat"]), lon=float(loc["long"])),
                sessions=sessions,
            ))
        return events

    def upcoming(self, season: int) -> list[dict]:
        today = dt.date.today()
        out = []
        for race in _paged(str(season), "Races"):
            if dt.date.fromisoformat(race["date"]) < today:
                continue
            out.append({"round": int(race["round"]), "name": race["raceName"], "date": race["date"],
                        "start_utc": f"{race['date']}T{race.get('time', '00:00:00Z')}",
                        "circuit": race["Circuit"]["circuitName"],
                        "country": race["Circuit"]["Location"]["country"],
                        "sessions": (["sprint"] if "Sprint" in race else []) + ["race"]})
        return out

    def session(self, season: int, event: Event, ref: SessionRef) -> SessionData:
        rnd = event.round
        if ref.type == SessionType.QUALIFYING:
            return self._qualifying(season, event, ref)
        path, key = (f"{season}/{rnd}/sprint", "SprintResults") if ref.type == SessionType.SPRINT \
            else (f"{season}/{rnd}/results", "Results")
        races = _paged(path, key)
        rows = races[0][key] if races else []
        winner_time = None
        results = []
        for r in rows:
            d = r["Driver"]
            status = classify_status(r["status"])
            t = int(r["Time"]["millis"]) / 1000 if "Time" in r and "millis" in r["Time"] else None
            if r["positionText"].isdigit() and winner_time is None and t is not None:
                winner_time = t
            gap_laps = None
            if r["status"].startswith("+") and "Lap" in r["status"]:
                gap_laps = int(r["status"].split()[0].lstrip("+"))
            results.append(Result(
                position=int(r["position"]) if r["positionText"].isdigit() else None,
                number=r["number"],
                competitors=[Competitor(d["driverId"], f"{d['givenName']} {d['familyName']}",
                                        d.get("nationality"))],
                team=r["Constructor"]["name"], constructor=r["Constructor"]["name"],
                status=status, status_detail=r["status"],
                grid=int(r["grid"]) or None, laps=int(r["laps"]),
                time_s=t, gap_s=(t - winner_time) if t is not None and winner_time is not None else None,
                gap_laps=gap_laps, points=float(r["points"]),
            ))
        laps: list[Lap] = []
        if ref.type == SessionType.RACE:
            num = {r.competitors[0].id: r.number for r in results}
            for race in _paged(f"{season}/{rnd}/laps", "Laps"):
                for lap in race.get("Laps", []):
                    for t in lap["Timings"]:
                        laps.append(Lap(number=num.get(t["driverId"], t["driverId"]), lap=int(lap["number"]),
                                        time_s=parse_clock(t.get("time")),
                                        position=int(t["position"]) if t.get("position") else None))
            pits = _paged(f"{season}/{rnd}/pitstops", "PitStops")
            pit_keys = {(num.get(p["driverId"]), int(p["lap"])) for r in pits for p in r.get("PitStops", [])}
            for lp in laps:
                lp.pit = (lp.number, lp.lap) in pit_keys
        urls = [f"{BASE}/{season}/{rnd}"]
        if ref.type == SessionType.SPRINT and season >= 2023:
            laps = [lp for lp in openf1_laps(season, event.date, "Sprint") if lp.number in num_of(results)]
            if laps:
                urls.append(f"{OPENF1}/laps")
        elif ref.type == SessionType.SPRINT and season in (2021, 2022):
            fia, url = fia_sprint_laps(season, event)
            laps = [lp for lp in fia if lp.number in num_of(results)]
            if not laps:
                fia, url = tracing_laps(season, event.name, ("Sprint Qualifying", "Sprint"))
                laps = [lp for lp in fia if lp.number in num_of(results)]
            if laps:
                urls.append(url)
        return SessionData(series="f1", season=season, event_id=event.id, session=ref,
                           results=results, laps=laps, sector_count=3 if any(lp.sectors for lp in laps) else None,
                           source_urls=urls)

    def _qualifying(self, season: int, event: Event, ref: SessionRef) -> SessionData:
        races = _paged(f"{season}/{event.round}/qualifying", "QualifyingResults")
        results = []
        for q in (races[0]["QualifyingResults"] if races else []):
            d = q["Driver"]
            best = min((t for t in (parse_clock(q.get(k)) for k in ("Q3", "Q2", "Q1")) if t), default=None)
            results.append(Result(
                position=int(q["position"]), number=q["number"],
                competitors=[Competitor(d["driverId"], f"{d['givenName']} {d['familyName']}", d.get("nationality"))],
                team=q["Constructor"]["name"], constructor=q["Constructor"]["name"],
                status=Status.FINISHED, time_s=best,
            ))
        return SessionData(series="f1", season=season, event_id=event.id, session=ref, results=results,
                           source_urls=[f"{BASE}/{season}/{event.round}/qualifying"])
