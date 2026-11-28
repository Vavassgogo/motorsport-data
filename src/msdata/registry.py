from __future__ import annotations

from .adapters.base import Adapter
from .adapters.f1 import F1Adapter
from .adapters.motogp import MotoGPAdapter
from .adapters.nascar import NascarAdapter


def all_adapters() -> dict[str, Adapter]:
    adapters: list[Adapter] = [
        F1Adapter(),
        MotoGPAdapter("motogp"), MotoGPAdapter("moto2"), MotoGPAdapter("moto3"),
        NascarAdapter("nascar-cup"), NascarAdapter("nascar-oreilly"), NascarAdapter("nascar-truck"),
    ]
    return {a.info.id: a for a in adapters}
