"""Season statistics for every driver, written next to the calendar as drivers.json.

The Replay app's "My drivers" tab reads this file, so it never has to download a
whole season of lap data to show one driver's numbers.

Overtakes are counted from the timing, not from video: at every timing line
(the finish line, plus sector lines when the series publishes them) the cars are
put in the order they crossed it. A pass is a car that crossed the previous line
ahead of you and this line behind you, both on the same lap. Only on-track passes
count: laps with a pit stop, and laps much slower than the car's normal pace
(pit stops a source doesn't flag, cautions, crashes), are left out for both cars.
In multi-class racing only cars of the same class are compared. Passes made
between two lines are not seen, so the counts are a floor.
"""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

MAIN_SESSION = "race"
SLOW = 1.10  # a lap this much slower than the car's median is not racing pace


def _crossings(laps: list[dict], sector_count: int | None) -> dict[str, dict[tuple[int, int], tuple[float, bool]]]:
    """number -> {(lap, line): (race time at the line, pitted on that lap)}.

    line 0..n-1 are the sector ends; the last one is the finish line.
    """
    by_car: dict[str, list[dict]] = defaultdict(list)
    for lp in laps:
        by_car[str(lp["number"])].append(lp)
    out: dict[str, dict[tuple[int, int], tuple[float, bool]]] = {}
    for num, rows in by_car.items():
        rows.sort(key=lambda r: r["lap"])
        times = sorted(r["time_s"] for r in rows if r.get("time_s"))
        med = times[len(times) // 2] if times else None
        slow = set()
        for r in rows:
            if med and r.get("time_s") and r["time_s"] > SLOW * med:
                slow.update((r["lap"], r["lap"] + 1))  # the stop and the lap after it
        t = 0.0
        pts: dict[tuple[int, int], tuple[float, bool]] = {}
        for r in rows:
            lap_time = r.get("time_s")
            end = r.get("elapsed_s")
            if end is None and r.get("position") is not None and not r.get("sectors"):
                # The source gives the running order at the line; that is all a
                # comparison at one line needs.
                pts[(r["lap"], 0)] = (float(r["position"]), bool(r.get("pit")) or r["lap"] in slow)
                continue
            if end is None:
                if lap_time is None:
                    break  # cannot place this car any further
                end = t + lap_time
            start = t
            pit = bool(r.get("pit")) or r["lap"] in slow
            secs = r.get("sectors") or []
            if sector_count and len(secs) == sector_count and all(s is not None for s in secs[:-1]):
                acc = start
                for i, s in enumerate(secs[:-1]):
                    acc += s
                    pts[(r["lap"], i)] = (acc, pit)
            pts[(r["lap"], sector_count - 1 if sector_count else 0)] = (end, pit)
            t = end
        out[num] = pts
    return out


def passes(laps: list[dict], sector_count: int | None,
           car_class: dict[str, str | None] | None = None) -> dict[str, tuple[int, int]]:
    """number -> (passes made, times passed) on track, between consecutive timing lines."""
    car_class = car_class or {}
    cross = _crossings(laps, sector_count)
    keys = sorted({k for pts in cross.values() for k in pts})
    made: dict[str, int] = defaultdict(int)
    lost: dict[str, int] = defaultdict(int)
    for prev, cur in zip(keys, keys[1:]):
        cars = [n for n, p in cross.items() if prev in p and cur in p and not p[cur][1] and not p[prev][1]]
        before = {n: cross[n][prev][0] for n in cars}
        after = {n: cross[n][cur][0] for n in cars}
        for i, a in enumerate(cars):
            for b in cars[i + 1:]:
                if car_class.get(a) != car_class.get(b):
                    continue
                if (before[a] < before[b]) and (after[a] > after[b]):
                    made[b] += 1
                    lost[a] += 1
                elif (before[a] > before[b]) and (after[a] < after[b]):
                    made[a] += 1
                    lost[b] += 1
    return {n: (made[n], lost[n]) for n in cross}


def lap1_positions(laps: list[dict]) -> dict[str, int]:
    """Running order at the end of lap 1."""
    cross = _crossings(laps, None)
    firsts = [(pts[(1, 0)][0], n) for n, pts in cross.items() if (1, 0) in pts]
    return {n: i + 1 for i, (_, n) in enumerate(sorted(firsts))}


def season_stats(season_dir: Path) -> dict:
    cal = json.loads((season_dir / "calendar.json").read_text())
    drivers: dict[str, dict] = {}
    for ev in cal["events"]:
        path = season_dir / ev["id"] / f"{MAIN_SESSION}.json"
        if not path.exists():
            continue
        data = json.loads(path.read_text())
        # Synthesized laps hold no real passes or lap-1 moves.
        laps = [] if data.get("approximate") else (data.get("laps") or [])
        classes = {str(r["number"]): r.get("car_class") for r in data["results"]}
        pmap = passes(laps, data.get("sector_count"), classes) if laps else {}
        l1 = lap1_positions(laps) if laps else {}
        for res in data["results"]:
            if res.get("guest"):
                continue                # ran in the race, not in the championship
            num = str(res["number"])
            for comp in res["competitors"]:
                d = drivers.setdefault(comp["id"], {
                    "id": comp["id"], "name": comp["name"], "numbers": [], "teams": [],
                    "starts": 0, "wins": 0, "podiums": 0, "retirements": 0, "points": 0.0,
                    "finishes": [], "passes_made": 0, "passed_by": 0, "lap1_net": 0,
                    "timing_races": 0, "races": []})
                if num not in d["numbers"]:
                    d["numbers"].append(num)
                if res.get("team") and res["team"] not in d["teams"]:
                    d["teams"].append(res["team"])
                pos, status = res.get("position"), res.get("status")
                if status in ("dns", "dnq"):
                    continue
                d["starts"] += 1
                d["points"] += res.get("points") or 0
                if pos == 1:
                    d["wins"] += 1
                if pos and pos <= 3:
                    d["podiums"] += 1
                if str(status).startswith("dnf"):
                    d["retirements"] += 1
                elif pos:
                    d["finishes"].append(pos)
                race = {"round": ev["round"], "event": ev["id"], "name": ev["name"], "position": pos,
                        "grid": res.get("grid"), "status": status, "car_class": res.get("car_class")}
                if num in pmap:
                    m, lo = pmap[num]
                    race.update(passes_made=m, passed_by=lo)
                    d["passes_made"] += m
                    d["passed_by"] += lo
                    d["timing_races"] += 1
                if num in l1 and res.get("grid"):
                    race["lap1_net"] = res["grid"] - l1[num]
                    d["lap1_net"] += race["lap1_net"]
                d["races"].append(race)
    rounds = len([e for e in cal["events"] if (season_dir / e["id"] / f"{MAIN_SESSION}.json").exists()])
    for d in drivers.values():
        f = d.pop("finishes")
        d["avg_finish"] = round(sum(f) / len(f), 2) if f else None
        d["best_finish"] = min(f) if f else None
        d["rounds_missed"] = max(rounds - d["starts"], 0)
    ordered = sorted(drivers.values(), key=lambda d: (-d["points"], -d["wins"], d["name"]))
    return {"series": cal["series"], "season": cal["season"], "rounds": rounds,
            "method": "on-track passes at timing lines; pit, caution and incident laps excluded; same class only", "drivers": ordered}
