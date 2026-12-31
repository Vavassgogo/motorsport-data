"""Common data model shared by every series adapter.

Every adapter converts its source into these dataclasses; the builder then
writes them out as JSON. The iOS apps and the Python predictor/replay read
only this format, so adding a series never touches the consumers.

Times are seconds (float). Positions are 1-based. Anything a source does not
provide is None rather than a guessed value.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class Status(str, Enum):
    FINISHED = "finished"          # took the flag (lapped cars included)
    DNF_MECHANICAL = "dnf_mechanical"
    DNF_ACCIDENT = "dnf_accident"  # crash, contact, fall
    DNF_OTHER = "dnf_other"        # retired, cause unknown or neither of the above
    DSQ = "dsq"
    DNS = "dns"                    # entered the session but did not start
    DNQ = "dnq"                    # did not qualify for this race


class SessionType(str, Enum):
    RACE = "race"
    SPRINT = "sprint"
    QUALIFYING = "qualifying"
    PRACTICE = "practice"


@dataclass
class Capabilities:
    results: bool = True
    grid: bool = False
    laps: bool = False        # per-lap times for every competitor
    sectors: bool = False     # split times inside each lap
    positions: bool = False   # x/y car positions (only F1 publishes these)
    classes: bool = False     # multi-class racing (WEC, IMSA)


@dataclass
class SeriesInfo:
    id: str
    name: str
    vehicle: str                       # "car" | "bike"
    source: str                        # human-readable data source, shown as credit
    capabilities: Capabilities
    spec_series: bool = False          # identical cars: no constructor development term
    first_season: int = 2022


@dataclass
class Circuit:
    id: str
    name: str
    locality: str | None = None
    country: str | None = None
    lat: float | None = None
    lon: float | None = None
    length_m: float | None = None


@dataclass
class SessionRef:
    id: str                 # unique inside the event, e.g. "race", "sprint", "q2"
    type: SessionType
    name: str
    start_utc: str | None = None


@dataclass
class Event:
    id: str                 # "{round:02d}-{slug}", unique inside the season
    round: int
    name: str
    circuit: Circuit
    date: str               # ISO date of the main race
    sessions: list[SessionRef] = field(default_factory=list)


@dataclass
class Competitor:
    id: str                 # stable id inside the series (driver/rider/crew)
    name: str
    nationality: str | None = None


@dataclass
class Result:
    position: int | None    # None when not classified
    number: str
    competitors: list[Competitor]   # one for sprint series, a crew for endurance
    team: str | None
    status: Status
    constructor: str | None = None  # manufacturer / chassis
    car_class: str | None = None
    grid: int | None = None
    laps: int | None = None
    time_s: float | None = None     # race time (finishers) or best lap (qualifying)
    gap_s: float | None = None
    gap_laps: int | None = None
    points: float | None = None
    status_detail: str | None = None  # source wording, e.g. "Engine", "Accident"
    # Ran in the race but not in the championship (Le Mans' LMP2 field in the WEC): shown
    # in the replay, left out of standings and predictions.
    guest: bool | None = None


@dataclass
class Lap:
    number: str             # car / bike number
    lap: int
    time_s: float | None
    sectors: list[float | None] | None = None
    position: int | None = None
    pit: bool = False
    valid: bool = True
    elapsed_s: float | None = None  # race time when the car crossed the line (start = 0)
    driver: str | None = None     # who was driving (endurance racing)
    flag: str | None = None       # track state as the lap ended, e.g. "GF", "FCY", "SC"


@dataclass
class SessionData:
    series: str
    season: int
    event_id: str
    session: SessionRef
    results: list[Result]
    laps: list[Lap] = field(default_factory=list)
    sector_count: int | None = None
    notes: list[str] = field(default_factory=list)
    source_urls: list[str] = field(default_factory=list)
    adapter_version: int = 1
    # True when `laps` were synthesized from the classification (msdata.approx), not timed.
    approximate: bool | None = None
    # For approximate sessions, what is real: "order" (always), and any of "grid", "gaps",
    # "checkpoints". Missing in files written before this was recorded (grid and gaps).
    approx_real: list[str] | None = None


def to_json(obj: Any) -> Any:
    """Dataclass -> plain JSON-ready structure, enums as their values, Nones dropped."""
    def clean(x: Any) -> Any:
        if isinstance(x, Enum):
            return x.value
        if isinstance(x, dict):
            return {k: clean(v) for k, v in x.items() if v is not None and v != []}
        if isinstance(x, list):
            return [clean(v) for v in x]
        return x
    return clean(asdict(obj))
