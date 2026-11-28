from __future__ import annotations

from .adapters.alkamel import SERIES as ALKAMEL, AlkamelAdapter, FallbackAdapter
from .adapters.base import Adapter
from .adapters.f1 import F1Adapter
from .adapters.fia_timing import FiaTimingAdapter
from .adapters.indycar import IndyCarAdapter
from .adapters.motogp import MotoGPAdapter
from .adapters.nascar import NascarAdapter
from .adapters.wikipedia import SERIES as WIKI, WikipediaAdapter


def all_adapters() -> dict[str, Adapter]:
    wiki = {s.id: WikipediaAdapter(s) for s in WIKI}
    alkamel = {s.id: AlkamelAdapter(s) for s in ALKAMEL}
    # Timing from Al Kamel where its classic public site answers; Wikipedia results otherwise.
    for sid in list(alkamel):
        if sid in wiki:
            alkamel[sid] = FallbackAdapter(alkamel[sid], wiki.pop(sid))
    # F2 / F3: Wikipedia results plus laps from the FIA's sector analysis PDFs.
    for sid in ("f2", "f3"):
        if sid in wiki:
            wiki[sid] = FiaTimingAdapter(wiki[sid], sid)
    # IndyCar: indycar.com results and section timing; Wikipedia if that feed fails.
    if "indycar" in wiki:
        wiki["indycar"] = FallbackAdapter(IndyCarAdapter(), wiki["indycar"])
    adapters: list[Adapter] = [
        MotoGPAdapter("motogp"), MotoGPAdapter("moto2"), MotoGPAdapter("moto3"), MotoGPAdapter("motoe"),
        NascarAdapter("nascar-cup"), NascarAdapter("nascar-oreilly"), NascarAdapter("nascar-truck"),
        *alkamel.values(),
        *wiki.values(),
        # F1 last: Jolpica's rate limit makes it by far the slowest to backfill.
        F1Adapter(),
    ]
    return {a.info.id: a for a in adapters}
