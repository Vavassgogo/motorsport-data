"""Approximate laps for races whose lap timing was never published.

Built from what is published about each car: its grid slot, the laps it completed, its
finishing time or gap, and where the series prints them, the standings at set points of
the race ("after 1h 30"). Each car runs at a steady pace between the points that are
known; everything in between is interpolated, so passes are not shown at their real
laps. Where a figure is missing it is filled in (see `complete`) and left out of
`Built.real`, which says which parts of the replay are real.

Sessions built this way are marked `approximate` and never count as lap timing.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .schema import Lap

LAP1_SPREAD_S = 0.8      # gap between consecutive grid slots as the field ends the opening lap
LAPPED_GAP_S = 4.0       # a lapped car takes the flag this long after the winner, then 1.5 s apart
FINISH_SPREAD_S = 1.5    # gap assumed between cars whose finishing gap is not published
NOTE = ("Approximate replay: built from the starting grid, laps completed and finishing times in the "
        "race classification. The start and the finish are real; positions in between are interpolated "
        "and passes are not shown at their real laps.")


@dataclass
class Entry:
    number: str
    grid: int | None          # None: started from the pit lane / back, or not published
    laps: int | None          # laps completed; None: not published
    time_s: float | None      # total race time; None for lapped cars, retirements, unpublished gaps
    finished: bool | None = None          # took the flag; None: judged from the laps completed
    marks: list[tuple[int, float]] = field(default_factory=list)   # known (laps, race time) on the way


@dataclass
class Built:
    laps: list[Lap]
    real: list[str]           # "order", and any of "grid", "gaps", "checkpoints"


def note(real: list[str]) -> str:
    """What is real and what is not, in one or two sentences."""
    if "grid" in real and "gaps" in real and "checkpoints" not in real:
        return NOTE
    known = ["the finishing order"]
    if "grid" in real:
        known.insert(0, "the starting grid")
    if "gaps" in real:
        known.append("the finishing gaps")
    if "checkpoints" in real:
        known.append("the standings at the published checkpoints")
    missing = [t for k, t in (("grid", "the starting order"), ("gaps", "the finishing gaps")) if k not in real]
    text = "Approximate replay. Real: " + ", ".join(known) + ". Everything in between is interpolated"
    return text + (f"; {' and '.join(missing)} {'were' if len(missing) > 1 else 'was'} not published and "
                   f"{'are' if len(missing) > 1 else 'is'} estimated." if missing else ".")


def complete(entries: list[Entry], full: int, t_win: float) -> list[str]:
    """Fill in what is missing, in place. `entries` are in finishing order, cars that did
    not finish last. Returns which parts were published for (nearly) every car."""
    known_grid = sum(1 for e in entries if e.grid)
    lead_lap = [e for e in entries if e.finished and (e.laps is None or e.laps >= full)]
    known_gap = sum(1 for e in lead_lap if e.time_s)
    real = ["order"]
    if entries and known_grid >= 0.6 * len(entries):
        real.append("grid")
    if len(lead_lap) > 1 and known_gap >= 0.7 * len(lead_lap):
        real.append("gaps")
    if sum(1 for e in entries if e.marks) >= 0.6 * len(entries) and entries:
        real.append("checkpoints")

    if "grid" not in real:
        for i, e in enumerate(entries, start=1):
            e.grid = i
    last = 0.0
    for e in entries:
        if not e.finished:
            continue
        if e.laps is None:
            e.laps = full
        if e.laps >= full:
            if e.time_s is None:
                e.time_s = t_win if last == 0 else last + FINISH_SPREAD_S
            last = max(last, e.time_s)
    out = [e for e in entries if not e.finished]
    for i, e in enumerate(out, start=1):
        if e.laps is None:        # when it stopped is not published: spread the stops over the race
            e.laps = max(1, round(full * (len(out) + 1 - i) / (len(out) + 1)))
    return real


def synthesize(entries: list[Entry]) -> list[Lap]:
    timed = [e for e in entries if e.time_s and (e.laps or 0) > 0]
    if not timed:
        return []
    winner = min(timed, key=lambda e: (-e.laps, e.time_s))
    full, t_win = winner.laps, winner.time_s
    pace = sorted(e.time_s / e.laps for e in timed)[len(timed) // 2]
    last_slot = max([e.grid or 0 for e in entries] + [len(entries)])
    plan: dict[str, tuple[int, float, float, list]] = {}     # number -> (laps, total time, start offset, marks)
    lapped = 0
    for e in sorted(entries, key=lambda e: (-(e.laps or 0), e.time_s or 1e12)):
        if (e.laps or 0) <= 0 or e.number in plan:
            continue
        offset = ((e.grid or last_slot + 1) - 1) * LAP1_SPREAD_S
        flagged = e.finished if e.finished is not None else e.laps >= 0.9 * full
        marks = sorted((k, t) for k, t in e.marks if 0 < k < e.laps)
        if e.time_s and (e.laps >= full or e.finished is None):
            total = e.time_s
        elif e.laps < full and flagged:
            # flagged a little after the winner, always before the winner could go round again
            total = t_win + min(LAPPED_GAP_S + 1.5 * lapped, 0.9 * pace)
            lapped += 1
        elif marks:
            total = marks[-1][1] + (e.laps - marks[-1][0]) * pace * 1.01
        else:
            total = e.laps * pace * 1.01 + offset             # retired: field pace until it stopped
        plan[e.number] = (e.laps, total, offset, [m for m in marks if m[1] < total])
    laps: list[Lap] = []
    for number, (n, total, offset, marks) in plan.items():
        # The race time at the line is a straight line between the points that are known.
        # The field ends lap 1 in grid order; that spread fades out to the next point.
        k1, t1 = marks[0] if marks else (n, total)
        knots = [(1, t1 / k1 + offset)] if k1 > 1 else []
        knots += [m for m in marks if m[0] > 1 or not knots] + [(n, total)]
        clean = [knots[0]]
        for k, t in knots[1:]:
            if k > clean[-1][0] and t > clean[-1][1]:
                clean.append((k, t))
        prev, seg = 0.0, 0
        for k in range(1, n + 1):
            while seg < len(clean) - 2 and k > clean[seg + 1][0]:
                seg += 1
            if len(clean) == 1:
                elapsed = clean[0][1] * k / clean[0][0]
            else:
                (ka, ta), (kb, tb) = clean[seg], clean[seg + 1]
                elapsed = ta + (tb - ta) * (k - ka) / (kb - ka)
            laps.append(Lap(number=number, lap=k, time_s=round(elapsed - prev, 3), elapsed_s=round(elapsed, 3)))
            prev = elapsed
    by_lap: dict[int, list[Lap]] = {}
    for lp in laps:
        by_lap.setdefault(lp.lap, []).append(lp)
    for rows in by_lap.values():
        for pos, lp in enumerate(sorted(rows, key=lambda x: x.elapsed_s), start=1):
            lp.position = pos
    return laps


def build(entries: list[Entry], full: int, t_win: float) -> Built:
    """Fill in what is missing, then run the race."""
    real = complete(entries, full, t_win)
    return Built(synthesize(entries), real)
