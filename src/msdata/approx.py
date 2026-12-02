"""Approximate laps for races whose lap timing was never published.

Built from what the classification does give for every car: its grid slot, the
laps it completed and its finishing time. Each car is run at a steady pace from
its grid slot to its real finishing time: the field ends the opening lap in grid
order and the finish (order and gaps) is real; everything in between is interpolated, and passes
are not shown at their real laps. Sessions built this way are marked
`approximate` and never count as lap timing.
"""
from __future__ import annotations

from dataclasses import dataclass

from .schema import Lap

LAP1_SPREAD_S = 0.8      # gap between consecutive grid slots as the field ends the opening lap
LAPPED_GAP_S = 4.0       # a lapped car takes the flag this long after the winner, then 1.5 s apart
NOTE = ("Approximate replay: built from the starting grid, laps completed and finishing times in the "
        "race classification. The start and the finish are real; positions in between are interpolated "
        "and passes are not shown at their real laps.")


@dataclass
class Entry:
    number: str
    grid: int | None          # None: started from the pit lane / back
    laps: int                 # laps completed
    time_s: float | None      # total race time; None for lapped cars and retirements


def synthesize(entries: list[Entry]) -> list[Lap]:
    timed = [e for e in entries if e.time_s and e.laps > 0]
    if not timed:
        return []
    winner = min(timed, key=lambda e: (-e.laps, e.time_s))
    full, t_win = winner.laps, winner.time_s
    pace = sorted(e.time_s / e.laps for e in timed)[len(timed) // 2]
    last_slot = max([e.grid or 0 for e in entries] + [len(entries)])
    plan: dict[str, tuple[int, float, float]] = {}     # number -> (laps, total time, start offset)
    lapped = 0
    for e in sorted(entries, key=lambda e: (-(e.laps or 0), e.time_s or 1e12)):
        if e.laps <= 0:
            continue
        offset = ((e.grid or last_slot + 1) - 1) * LAP1_SPREAD_S
        if e.time_s:
            total = e.time_s
        elif e.laps < full and e in _classified_lapped(entries, full):
            total = t_win + LAPPED_GAP_S + 1.5 * lapped       # flagged a little after the winner
            lapped += 1
        else:
            total = e.laps * pace * 1.01 + offset             # retired: field pace until it stopped
        plan[e.number] = (e.laps, total, offset)
    laps: list[Lap] = []
    for number, (n, total, offset) in plan.items():
        prev = 0.0
        for k in range(1, n + 1):
            # steady pace; the field ends lap 1 in grid order, and that spread fades
            # out evenly so the last lap ends on the real finishing time
            elapsed = total * k / n + offset * (n - k) / (n - 1) if n > 1 else total
            laps.append(Lap(number=number, lap=k, time_s=round(elapsed - prev, 3), elapsed_s=round(elapsed, 3)))
            prev = elapsed
    for k in {lp.lap for lp in laps}:
        for pos, lp in enumerate(sorted((x for x in laps if x.lap == k), key=lambda x: x.elapsed_s), start=1):
            lp.position = pos
    return laps


def _classified_lapped(entries: list[Entry], full: int) -> list[Entry]:
    """Cars that ran to the flag a lap or more down (within 10% of the distance)."""
    return [e for e in entries if not e.time_s and 0 < e.laps < full and e.laps >= 0.9 * full]
