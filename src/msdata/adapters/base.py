from __future__ import annotations

from abc import ABC, abstractmethod

from ..schema import Event, SeriesInfo, SessionData, SessionRef


class Adapter(ABC):
    """One adapter per data source; a source can serve several series (MotoGP/Moto2/Moto3)."""

    info: SeriesInfo

    @abstractmethod
    def calendar(self, season: int) -> list[Event]:
        """Events of the season that have finished (the builder skips future ones)."""

    @abstractmethod
    def session(self, season: int, event: Event, ref: SessionRef) -> SessionData:
        """Full results (and laps, where the source has them) for one session."""
