"""GT World Challenge Europe: calendar and standings from Wikipedia, results from the
series' own site, which lists every car of every race. (The Wikipedia season tables stop
at the points places in some years, and give one place to several crews.)"""
from __future__ import annotations

import re

from ..replays import tables
from ..replays.match import Table
from ..schema import Competitor, Event, Result, SessionData, SessionRef, SessionType, Status
from ..util import slug
from .base import Adapter

# Words that name a circuit in both sources.
_PLACES = ("paul ricard", "brands hatch", "monza", "spa", "misano", "magny", "nurburgring", "zandvoort", "barcelona",
           "portim", "valencia", "hockenheim", "imola", "jeddah")
_ALIAS = {"nevers": "magny", "algarve": "portim", "ricardo tormo": "valencia", "catalunya": "barcelona"}


def place(name: str) -> str | None:
    text = slug(name).replace("-", " ")
    for k, v in _ALIAS.items():
        text = text.replace(k, v)
    return next((p for p in _PLACES if re.search(rf"\b{p}", text)), None)


class GtwcAdapter(Adapter):
    version = 1

    def __init__(self, base: Adapter):
        self.base, self.info = base, base.info
        self.info.source = "gt-world-challenge-europe.com results; Wikipedia calendar and standings (CC BY-SA 4.0)"

    def _load(self, season: int):
        return self.base._load(season)

    def _races(self, season: int, event: Event) -> dict[str, Table]:
        """session id -> official classification of the event's races."""
        where = place(event.circuit.name) or place(event.name)
        got = [t for t in tables(self, self.info.id, season) if where and place(t.meeting) == where]
        got.sort(key=lambda t: t.race)
        return {"race" if len(got) == 1 else f"race{i}": t for i, t in enumerate(got, start=1)}

    def calendar(self, season: int) -> list[Event]:
        events = self.base.calendar(season)
        for ev in events:
            races = self._races(season, ev)
            if races:
                names = {s.id: s.name for s in ev.sessions}
                ev.sessions = [SessionRef(sid, SessionType.RACE, names.get(sid) or ("Race" if sid == "race" else f"R{sid[4:]}"))
                               for sid in races]
        return events

    def session(self, season: int, event: Event, ref: SessionRef) -> SessionData:
        table = self._races(season, event).get(ref.id)
        if not table:
            return self.base.session(season, event, ref)
        results = [Result(position=r.pos, number=r.number, competitors=[Competitor(slug(n), n) for n in r.names],
                          team=r.team or None, constructor=r.car or None, car_class="Overall",
                          status=Status.FINISHED if r.pos else (Status.DNF_OTHER if r.laps else Status.DNS), laps=r.laps)
                   for r in table.rows]
        return SessionData(series=self.info.id, season=season, event_id=event.id, session=ref, results=results,
                           source_urls=[table.url])

    def upcoming(self, season: int) -> list[dict]:
        return self.base.upcoming(season)

    def standings(self, season: int) -> dict | None:
        return self.base.standings(season)
