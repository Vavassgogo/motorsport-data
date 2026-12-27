from __future__ import annotations

from abc import ABC, abstractmethod

from ..schema import Event, SeriesInfo, SessionData, SessionRef


class Adapter(ABC):
    """One adapter per data source; a source can serve several series (MotoGP/Moto2/Moto3)."""

    info: SeriesInfo
    # Bump when the adapter's output changes; the builder refetches sessions written
    # by an older version instead of keeping them.
    version: int = 1

    # True where upcoming() reads a real schedule: an empty list then means the season is over.
    publishes_schedule = False

    @abstractmethod
    def calendar(self, season: int) -> list[Event]:
        """Events of the season that have finished (the builder skips future ones)."""

    def upcoming(self, season: int) -> list[dict]:
        """Events still to run this season: [{round, name, date, circuit, sessions: [type, ...]}].

        Sources that don't publish a schedule return nothing; the apps then show
        no date for the next race rather than a guessed one.
        """
        return []

    def standings(self, season: int) -> dict | None:
        """The championship tables as the series publishes them (official points), where
        a source has them: {"source_url", "classes": [{"class", "drivers": [...], "teams": [...]}]}."""
        return None

    @abstractmethod
    def session(self, season: int, event: Event, ref: SessionRef) -> SessionData:
        """Full results (and laps, where the source has them) for one session."""
