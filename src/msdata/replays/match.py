"""Finds, among the race classifications a source publishes for a season, the one that is
a given race, and copies its figures onto the results."""
from __future__ import annotations

from dataclasses import dataclass, field

from .. import approx
from ..schema import Result, SessionData, Status


@dataclass
class Row:
    number: str
    driver: str = ""                 # slug; empty when the source only gives the car number
    pos: int | None = None
    laps: int | None = None
    time_s: float | None = None      # total race time
    grid: int | None = None
    finished: bool = True
    marks: list[tuple[int, float]] = field(default_factory=list)
    names: list[str] = field(default_factory=list)       # the crew, as printed
    team: str = ""
    car: str = ""


@dataclass
class Table:
    """One race classification, in the order printed."""
    url: str
    title: str
    rows: list[Row]
    credit: str = ""
    meeting: str = ""
    race: str = ""


# Two races of one meeting agree on 50 to 80 % of the pairs of cars; a race and its own
# amended classification on more than this.
_ALIKE = 0.88
# No race averages a lap this slow (seconds), red flags included.
_SLOWEST = 900.0


def _num(n: str) -> str:
    return str(n).strip().lstrip("0") or "0"


def same_cars(ours: list[str], theirs: list[str]) -> dict[str, str]:
    """Our car numbers -> the other source's. One may print "07" for the other's "7", but
    7 and 007 can also be two cars (WEC): the same writing goes first."""
    out = {n: n for n in ours if n in theirs}
    left: dict[str, list[str]] = {}
    for n in dict.fromkeys(theirs):
        if n not in out.values():
            left.setdefault(_num(n), []).append(n)
    for n in ours:
        if n not in out and len(left.get(_num(n), [])) == 1:
            out[n] = left.pop(_num(n))[0]
    return out


def _person(s: str) -> tuple[str, str]:
    p = [x for x in s.split("-") if x and x not in ("jr", "sr")]
    return (p[-1], p[0][:1]) if p else ("", "")


def pair(results: list[Result], rows: list[Row]) -> dict[int, Row]:
    """id(result) -> its row: by driver where the source names them, else by car number."""
    by_driver = {r.driver: r for r in rows if r.driver}
    by_person: dict[tuple, list[Row]] = {}
    by_number: dict[str, list[Row]] = {}
    cars = same_cars([r.number for r in results], [r.number for r in rows])
    for r in rows:
        if r.driver:
            by_person.setdefault(_person(r.driver), []).append(r)
        by_number.setdefault(r.number, []).append(r)
    out: dict[int, Row] = {}
    used: set[int] = set()
    for res in results:
        hit = None
        for c in res.competitors:
            hit = by_driver.get(c.id)
            if hit is None and len(by_person.get(_person(c.id), [])) == 1:
                hit = by_person[_person(c.id)][0]
            if hit is not None:
                break
        if hit is None and len(by_number.get(cars.get(res.number), [])) == 1:
            hit = by_number[cars[res.number]][0]
        if hit is not None and id(hit) not in used:
            used.add(id(hit))
            out[id(res)] = hit
    return out


def score(results: list[Result], rows: list[Row]) -> float:
    """How well a classification fits the results: 1.0 is the same order in every class.
    Two races of a weekend share their cars, so only the order tells them apart: either most
    cars are exactly in place, or (penalties given after the race move one car and shift all
    behind it) nearly every pair of cars is in the same order."""
    ranked = [r for r in results if r.position]
    if len(ranked) < 3:
        return 0.0
    link = pair(ranked, rows)
    if len(link) < 0.6 * len(ranked):
        return 0.0
    index = {id(r): i for i, r in enumerate(rows)}
    same = total = agree = pairs = 0
    for cls in {r.car_class for r in ranked}:
        mine = sorted((r for r in ranked if r.car_class == cls and id(r) in link), key=lambda r: r.position)
        at = [index[id(link[id(r)])] for r in mine]
        same += sum(a == b for a, b in zip(at, sorted(at)))
        total += len(mine)
        agree += sum(a < b for i, a in enumerate(at) for b in at[i + 1:])
        pairs += len(at) * (len(at) - 1) // 2
    exact = same / total if total else 0.0
    alike = agree / pairs if pairs else 0.0
    return max(exact, 0.98 * alike if alike >= _ALIKE else 0.0)


def best(results: list[Result], tables: list[Table], least: float = 0.5) -> Table | None:
    scored = [(score(results, t.rows), t) for t in tables]
    top = max(scored, key=lambda x: x[0], default=(0.0, None))
    return top[1] if top[0] >= least else None


def apply_grid(data: SessionData, tables: list[Table]) -> None:
    """Starting places from a source that has them, for results without any."""
    if any(r.grid for r in data.results):
        return
    table = best(data.results, tables)
    if table is None:
        return
    link = pair(data.results, table.rows)
    for res in data.results:
        if id(res) in link:
            res.grid = link[id(res)].grid
    data.source_urls = list(data.source_urls or []) + [table.url]
    data.notes = list(data.notes or []) + [table.credit]


def finished(res: Result) -> bool:
    return res.status == Status.FINISHED and res.position is not None


def order_key(res: Result):
    return (not finished(res), res.position or 10_000)


def leader(rows: list[Row]) -> Row | None:
    """The winner's row, once the mistakes a printed table can hold are put right."""
    timed = [r for r in rows if r.laps and r.time_s]
    if not timed:
        return None
    top = max(r.laps for r in timed)
    lead = next((r for r in timed if r.pos == 1 and r.laps == top), None) or min((r for r in timed if r.laps == top), key=lambda r: r.time_s)
    if lead.time_s / lead.laps > _SLOWEST:               # "23:28:32" is 23 min 28.32 s
        off = lead.time_s - lead.time_s / 60
        for r in timed:
            r.time_s = round(r.time_s - off, 4)
        if lead.time_s / lead.laps > _SLOWEST:
            return None
    for r in timed:
        # A lapped car printed with the winner's laps, or a gap that lost its point.
        if r is not lead and r.laps == top and not -60 < r.time_s - lead.time_s < 3 * max(120.0, lead.time_s / top):
            r.time_s, r.laps = None, top - 1 if r.time_s < lead.time_s else top
    return lead


def apply(data: SessionData, table: Table) -> bool:
    """Approximate laps from a classification; its figures go onto the results too."""
    link = pair(data.results, table.rows)
    lead = leader(table.rows)
    if lead is None:
        return False
    entries, seen = [], set()
    index = {id(r): i for i, r in enumerate(table.rows)}
    linked = [r for r in data.results if id(r) in link]
    for res in sorted(linked, key=lambda r: index[id(link[id(r)])]):
        row = link[id(res)]
        if res.status in (Status.DNS, Status.DNQ) or row.laps == 0:
            continue
        res.laps = row.laps if row.laps is not None else res.laps
        res.grid = row.grid or res.grid
        done = row.finished
        if row.time_s and done and row.laps == lead.laps:
            res.time_s = row.time_s
            res.gap_s = round(row.time_s - lead.time_s, 4) if row is not lead else None
        if res.number in seen:                 # two drivers under one number: one car on track
            continue
        seen.add(res.number)
        entries.append(approx.Entry(res.number, res.grid if (res.grid or 0) > 0 else None, row.laps, row.time_s if done else None, done,
                                    list(row.marks)))
    entries.sort(key=lambda e: not e.finished)
    if len(entries) < 3:
        return False
    built = approx.build(entries, lead.laps, lead.time_s)
    if not built.laps:
        return False
    data.laps, data.sector_count, data.approximate, data.approx_real = built.laps, None, True, built.real
    data.source_urls = list(data.source_urls or []) + [table.url]
    data.notes = list(data.notes or []) + [approx.note(built.real)] + ([table.credit] if table.credit else [])
    return True


def apply_order(data: SessionData, laps: int, lap_s: float, where: str) -> bool:
    """Nothing but the finishing order is published: run it over the usual distance."""
    entries, seen = [], set()
    for res in sorted(data.results, key=order_key):
        if res.status in (Status.DNS, Status.DNQ) or res.number in seen or res.laps == 0:
            continue
        seen.add(res.number)
        done = finished(res)
        entries.append(approx.Entry(res.number, res.grid if (res.grid or 0) > 0 else None,
                                    res.laps, None, done))
    ran = [e.laps for e in entries if e.laps]
    full = max(ran) if ran else laps
    if len(entries) < 3 or not any(e.finished for e in entries):
        return False
    built = approx.build(entries, full, full * lap_s)
    if not built.laps:
        return False
    data.laps, data.sector_count, data.approximate, data.approx_real = built.laps, None, True, built.real
    data.notes = list(data.notes or []) + [approx.note(built.real)] + \
        ([] if ran else [f"The race distance was not published either: {where}."])
    return True
