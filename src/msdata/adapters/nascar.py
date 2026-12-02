"""NASCAR Cup, O'Reilly Auto Parts (ex-Xfinity) and Truck series via NASCAR's
public JSON feeds (cf.nascar.com). Results include retirement causes and the
feed has every car's lap times and running position.
"""
from __future__ import annotations

import datetime as dt

from ..http import FetchError, fetch_json
from ..schema import (Capabilities, Circuit, Competitor, Event, Lap, Result, SeriesInfo,
                      SessionData, SessionRef, SessionType, Status)
from ..util import slug
from .base import Adapter

FEED = "https://cf.nascar.com/cacher"
_SERIES = {"nascar-cup": (1, "NASCAR Cup Series"),
           "nascar-oreilly": (2, "NASCAR O'Reilly Auto Parts Series"),
           "nascar-truck": (3, "NASCAR Truck Series")}

_ACCIDENT_WORDS = ("accident", "crash", "dvp", "damage", "wreck")
_MECH_WORDS = ("engine", "fuel", "transmission", "gear", "brake", "suspension", "electrical",
               "overheat", "rear gear", "oil", "vibration", "axle", "drivetrain", "power steering",
               "clutch", "battery", "tire", "hub", "radiator", "ignition", "mechanical")


def _status(text: str) -> Status:
    s = (text or "").lower()
    if s in ("running", ""):
        return Status.FINISHED
    if "disqual" in s:
        return Status.DSQ
    if any(w in s for w in _ACCIDENT_WORDS):
        return Status.DNF_ACCIDENT
    if any(w in s for w in _MECH_WORDS):
        return Status.DNF_MECHANICAL
    return Status.DNF_OTHER


class NascarAdapter(Adapter):
    publishes_schedule = True
    def __init__(self, series_id: str):
        self.series_id = series_id
        self.num, name = _SERIES[series_id]
        self.info = SeriesInfo(
            id=series_id, name=name, vehicle="car",
            source="NASCAR public results feed (cf.nascar.com)",
            capabilities=Capabilities(results=True, grid=True, laps=True),
            spec_series=True, first_season=2022,
        )

    def calendar(self, season: int) -> list[Event]:
        today = dt.date.today()
        races = fetch_json(f"{FEED}/{season}/{self.num}/race_list_basic.json", cache=False)
        races = [r for r in races if r.get("race_type_id") == 1 and dt.date.fromisoformat(r["race_date"][:10]) < today]
        races.sort(key=lambda r: r["race_date"])
        events = []
        for rnd, r in enumerate(races, start=1):
            events.append(Event(
                id=f"{rnd:02d}-{slug(r['track_name'])}", round=rnd, name=r["race_name"],
                date=r["race_date"][:10],
                circuit=Circuit(id=str(r["track_id"]), name=r["track_name"]),
                sessions=[SessionRef(f"race|{r['race_id']}", SessionType.RACE, "Race", r["race_date"])],
            ))
        return events

    def upcoming(self, season: int) -> list[dict]:
        today = dt.date.today()
        races = fetch_json(f"{FEED}/{season}/{self.num}/race_list_basic.json", cache=False)
        races = sorted((r for r in races if r.get("race_type_id") == 1), key=lambda r: r["race_date"])
        out = []
        for rnd, r in enumerate(races, start=1):
            if dt.date.fromisoformat(r["race_date"][:10]) < today:
                continue
            out.append({"round": rnd, "name": r["race_name"], "date": r["race_date"][:10],
                        "start_utc": r["race_date"], "circuit": r["track_name"], "sessions": ["race"]})
        return out

    def session(self, season: int, event: Event, ref: SessionRef) -> SessionData:
        public_id, race_id = ref.id.split("|")
        base = f"{FEED}/{season}/{self.num}/{race_id}"
        feed = fetch_json(f"{base}/weekend-feed.json") or {}
        if not feed.get("weekend_race"):
            return self._from_lap_feed(season, event, ref, public_id, base)
        wr = feed["weekend_race"][0]
        results = []
        for r in sorted(wr["results"], key=lambda x: x["finishing_position"] or 999):
            if not r["finishing_position"]:       # entered but failed to qualify
                continue
            st = _status(r["finishing_status"])
            results.append(Result(
                position=r["finishing_position"], number=r["car_number"],
                competitors=[Competitor(str(r["driver_id"]), r["driver_fullname"].replace("*", "").strip())],
                team=r["team_name"], constructor=r.get("car_make"),
                status=st, status_detail=r["finishing_status"] or None,
                grid=r["starting_position"] or None, laps=r["laps_completed"],
                points=r.get("points_earned"),
            ))
        laps: list[Lap] = []
        try:
            for car in fetch_json(f"{base}/lap-times.json")["laps"]:
                for lp in car["Laps"]:
                    if lp["Lap"] == 0:
                        continue
                    laps.append(Lap(number=car["Number"], lap=lp["Lap"], time_s=lp["LapTime"],
                                    position=lp.get("RunningPos")))
        except FetchError:
            pass
        return SessionData(series=self.series_id, season=season, event_id=event.id,
                           session=SessionRef(public_id, ref.type, ref.name, ref.start_utc),
                           results=results, laps=laps, source_urls=[f"{base}/weekend-feed.json"],
                           notes=["NASCAR classifies every starter; retired cars keep their finishing position."])

    def _from_lap_feed(self, season: int, event: Event, ref: SessionRef, public_id: str, base: str) -> SessionData:
        """Some races have an empty results feed but a full lap feed (2024 Martinsville,
        O'Reilly): the final running order and laps completed give the classification."""
        cars = fetch_json(f"{base}/lap-times.json")["laps"]
        leader = next((c for c in cars if c.get("RunningPos") == 1), None)
        most = len([x for x in leader["Laps"] if x["Lap"] > 0]) if leader else 0
        results, laps = [], []
        for c in sorted(cars, key=lambda c: c.get("RunningPos") or 999):
            done = [x for x in c["Laps"] if x["Lap"] > 0]
            if not c.get("RunningPos"):
                continue
            results.append(Result(
                position=c["RunningPos"], number=c["Number"],
                competitors=[Competitor(str(c.get("NASCARDriverID") or c["FullName"]),
                                        c["FullName"].replace("*", "").strip())],
                team=None, constructor=c.get("Manufacturer"),
                status=Status.FINISHED if len(done) >= most else Status.DNF_OTHER, laps=len(done),
            ))
            laps += [Lap(number=c["Number"], lap=x["Lap"], time_s=x["LapTime"], position=x.get("RunningPos"))
                     for x in done]
        return SessionData(series=self.series_id, season=season, event_id=event.id,
                           session=SessionRef(public_id, ref.type, ref.name, ref.start_utc),
                           results=results, laps=laps, source_urls=[f"{base}/lap-times.json"],
                           notes=["NASCAR's results feed is empty for this race: the classification is the "
                                  "final running order from its lap feed. Teams and points aren't included."])
