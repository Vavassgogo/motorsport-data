from __future__ import annotations

from .adapters.base import Adapter
from .adapters.f1 import F1Adapter
from .adapters.motogp import MotoGPAdapter
from .adapters.nascar import NascarAdapter


def all_adapters() -> dict[str, Adapter]:
    # F1 last: Jolpica's rate limit makes it by far the slowest to backfill.
    adapters: list[Adapter] = [
        MotoGPAdapter("motogp"), MotoGPAdapter("moto2"), MotoGPAdapter("moto3"),
        NascarAdapter("nascar-cup"), NascarAdapter("nascar-oreilly"), NascarAdapter("nascar-truck"),
        F1Adapter(),
    ]
    return {a.info.id: a for a in adapters}
