from __future__ import annotations

from .adapters.alkamel import SERIES as ALKAMEL, AlkamelAdapter, FallbackAdapter
from .adapters.base import Adapter
from .adapters.f1 import F1Adapter
from .adapters.fia_timing import FiaTimingAdapter
from .adapters.gtwc import GtwcAdapter
from .adapters.indycar import IndyCarAdapter
from .adapters.motogp import MotoGPAdapter
from .adapters.nascar import NascarAdapter
from .adapters.wikipedia import SERIES as WIKI, STANDINGS_ONLY, WikipediaAdapter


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
    # GT World Challenge Europe: every car's result from the series' own site.
    if "gtwc-europe" in wiki:
        wiki["gtwc-europe"] = GtwcAdapter(wiki["gtwc-europe"])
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
    out = {a.info.id: a for a in adapters}
    # Official championship tables for the series whose results come from their own feeds.
    for cfg in STANDINGS_ONLY:
        if cfg.id in out and type(out[cfg.id]).standings is Adapter.standings:
            out[cfg.id].standings = WikipediaAdapter(cfg).standings
    return out
