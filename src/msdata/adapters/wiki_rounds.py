"""Race classifications from Wikipedia's per-round articles ("2022 Sakhir Formula 2
round"): for every car its grid slot, laps completed and finishing time or gap.
The season article's standings table, which the results come from, has none of these.
"""
from __future__ import annotations

import json
import re
import urllib.parse

from ..http import FetchError, fetch
from ..util import parse_clock, slug
from ..wikitable import tables_with_context

API = "https://en.wikipedia.org/w/api.php"


def _html(title: str, cache: bool = True) -> str | None:
    q = urllib.parse.urlencode({"action": "parse", "page": title, "redirects": 1, "prop": "text",
                                "format": "json", "formatversion": 2})
    try:
        d = json.loads(fetch(f"{API}?{q}", cache=cache))
    except (FetchError, ValueError):
        return None
    return None if "error" in d else d["parse"]["text"]


def round_titles(season_html: str, series_words: str) -> list[str]:
    """Round article titles linked from a season article, in page order.
    series_words: "Formula_2" or "Formula_3"."""
    seen: list[str] = []
    for m in re.finditer(rf'href="/wiki/(\d{{4}}_[^"#:]*?{series_words}_round)"', season_html):
        t = urllib.parse.unquote(m.group(1)).replace("_", " ")
        if t not in seen:
            seen.append(t)
    return seen


def _int(text: str) -> int | None:
    m = re.match(r"\s*(\d+)", text or "")
    return int(m.group(1)) if m else None


def classifications(html: str) -> list[list[dict]]:
    """Every race classification table of a round article: rows of
    {pos, number, driver (slug), laps, time_s (winner), gap_s, grid, text}."""
    out = []
    for _path, t in tables_with_context(html):
        if len(t) < 4:
            continue
        head = [c.text.strip().lower() for c in t[0]]
        col = lambda *names: next((i for i, h in enumerate(head) if h.startswith(names)), None)
        ci = {"pos": col("pos"), "no": col("no"), "driver": col("driver"), "laps": col("laps"),
              "time": col("time"), "grid": col("grid")}
        if None in (ci["pos"], ci["driver"], ci["laps"], ci["time"]):
            continue
        rows = []
        for r in t[1:]:
            if len(r) <= max(v for v in ci.values() if v is not None):
                continue
            pos_text = r[ci["pos"]].text.strip()
            name = re.sub(r"\[.*?\]|\(.*?\)", "", r[ci["driver"]].text).strip()
            laps = _int(r[ci["laps"]].text)
            if not name or laps is None or name.lower().startswith(("fastest", "source")):
                continue
            time_text = r[ci["time"]].text.strip().split()[0] if r[ci["time"]].text.strip() else ""
            time_s = gap_s = None
            if re.fullmatch(r"\+?(?:\d+:)?\d+:\d+\.\d+|\+?\d+\.\d+", time_text):
                val = parse_clock(time_text.lstrip("+"))
                if time_text.startswith("+"):
                    gap_s = val
                else:
                    time_s = val
            rows.append({"pos": _int(pos_text), "number": (r[ci["no"]].text.strip() if ci["no"] is not None else ""),
                         "driver": slug(name), "laps": laps, "time_s": time_s, "gap_s": gap_s,
                         "grid": _int(r[ci["grid"]].text) if ci["grid"] is not None else None,
                         "text": r[ci["time"]].text.strip()})
        if len(rows) >= 6 and rows[0]["time_s"]:
            out.append(rows)
    return out
