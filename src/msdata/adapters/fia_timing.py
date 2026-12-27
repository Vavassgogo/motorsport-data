"""Lap and sector timing for FIA Formula 2 and Formula 3, from the FIA's published
"Sector Analysis" PDFs (fia.com documents, one per race).

Results still come from Wikipedia; this adds the laps. The documents are named
after the Formula 1 weekend they support:

    {year}_{f1 round:02d}_{country}_{f2|f3}_r{1|2}_timing_{sprint|feature}racesectoranalysis_v01.pdf

so each event is matched to the F1 round on the same weekend (Jolpica schedule).
Every row gives the three sector times and the lap time; lap 1 has no first
sector and ends with the time of day instead, so lap 1 is rebuilt from the
crossing times (to the second) and the race start is estimated from them.
"""
from __future__ import annotations

import datetime as dt
import io
import re

from ..http import FetchError, fetch, fetch_json
from ..schema import Lap, SessionData, SessionRef, SessionType, Event
from ..util import parse_clock
from .base import Adapter

BASES = ("https://www.fia.com/sites/default/files", "https://api.fia.com/sites/default/files")
COUNTRY = {
    "Australia": ["aus"], "China": ["chn"], "Japan": ["jpn"], "Bahrain": ["brn", "bhr"],
    "Saudi Arabia": ["ksa", "sau"], "USA": ["usa"], "United States": ["usa"], "Italy": ["ita"],
    "Monaco": ["mon", "mco"], "Spain": ["esp"], "Canada": ["can"], "Austria": ["aut"], "UK": ["gbr"],
    "United Kingdom": ["gbr"], "Belgium": ["bel"], "Hungary": ["hun"], "Netherlands": ["ned", "nld"],
    "Azerbaijan": ["aze"], "Singapore": ["sgp"], "Mexico": ["mex"], "Brazil": ["bra"], "Qatar": ["qat"],
    "UAE": ["uae", "are"], "United Arab Emirates": ["uae", "are"], "Portugal": ["por"],
}
_THREE = re.compile(r"^(?:\d+:)?\d{1,2}\.\d{3}$")
_CLOCK = re.compile(r"^\d{1,2}:\d{1,2}:\d{2}$")   # "9:9:05" happens (Spa 2025)
_HEAD = re.compile(r"(\d{1,2})\s+([A-Z][^\d]*?[A-Z]{2,}[A-Z' -]*)(?=\s+\d{1,2}\s+[A-Z]|$)")


def _f1_weekends(season: int) -> list[dict]:
    data = fetch_json(f"https://api.jolpi.ca/ergast/f1/{season}.json?limit=100")
    return data["MRData"]["RaceTable"]["Races"]


def candidate_urls(season: int, event_date: str, series: str, session_id: str,
                   weekends: list[dict]) -> list[str]:
    """Document URLs to try for one F2/F3 race, nearest F1 weekend first."""
    try:
        day = dt.date.fromisoformat(event_date)
    except ValueError:
        return []
    near = sorted(weekends, key=lambda r: abs((dt.date.fromisoformat(r["date"]) - day).days))
    near = [r for r in near if abs((dt.date.fromisoformat(r["date"]) - day).days) <= 3][:1]
    kind = "sprint" if session_id == "sprint" else "feature"
    num = 1 if kind == "sprint" else 2
    out = []
    for r in near:
        for cc in COUNTRY.get(r["Circuit"]["Location"]["country"], [r["Circuit"]["Location"]["country"][:3].lower()]):
            for v in ("v01", "v02"):
                name = f"{season}_{int(r['round']):02d}_{cc}_{series}_r{num}_timing_{kind}racesectoranalysis_{v}.pdf"
                out += [f"{b}/{name}" for b in BASES]
    return out


EVENT_PAGES = {"f2": ("formula-2-championship", "fia-formula-2"),
               "f3": ("fia-formula-3-championship", "fia-formula-3")}
# "featurerace1..." / "featurerace2..." on weekends with two feature races (Baku 2026).
_DOC = re.compile(r"(\d{4})_(\d{2})_([a-z]{3})_(f[23])_r(\d)_timing_(sprint|feature)race\d?"
                  r"(sectoranalysis|historychart)_v(\d+)(?:_(\d+))?\.pdf$")


def document_index(series: str, season: int) -> list[dict]:
    """Every race timing document the FIA's event pages link to for one season.

    The file names follow the Formula 1 calendar as first published (2023 kept the
    cancelled Imola and China rounds in its numbering), so they can't be guessed
    reliably; the event pages list the real ones."""
    ch, name = EVENT_PAGES[series]
    root = "https://www.fia.com"
    events: set[str] = set()
    for suffix in ("", "-0", "-1", "-2"):     # the season listing's address varies by year
        try:
            html = fetch(f"{root}/events/{ch}/season-{season}/{name}{suffix}").decode("utf-8", "ignore")
        except FetchError:
            continue
        events |= set(re.findall(rf"/events/{ch}/season-{season}/[a-z0-9-]+", html))
    docs: dict[str, dict] = {}
    for ev in sorted(events):
        for sub in ("", "/eventtiming-information"):
            try:
                html = fetch(root + ev + sub).decode("utf-8", "ignore")
            except FetchError:
                continue
            for href in re.findall(r'href="([^"]+\.pdf)"', html):
                m = _DOC.search(href)
                if not m or int(m.group(1)) != season or m.group(4) != series:
                    continue
                url = href if href.startswith("http") else root + href
                docs[url] = {"url": url, "round": int(m.group(2)), "cc": m.group(3), "race": int(m.group(5)),
                             "kind": m.group(6), "doc": m.group(7),
                             "version": (int(m.group(8)), int(m.group(9) or 0))}
    return list(docs.values())


def indexed_urls(docs: list[dict], season: int, event_date: str, session_id: str,
                 weekends: list[dict]) -> list[tuple[str, str]]:
    """(url, 'sectoranalysis' | 'historychart') for one race, from the document index:
    same country as the supporting F1 weekend, round number within two of it (the
    documents' numbering drifts with cancelled rounds), sector analysis first."""
    try:
        day = dt.date.fromisoformat(event_date)
    except ValueError:
        return []
    near = [r for r in weekends if abs((dt.date.fromisoformat(r["date"]) - day).days) <= 3]
    if not near:
        return []
    r = min(near, key=lambda r: abs((dt.date.fromisoformat(r["date"]) - day).days))
    ccs = COUNTRY.get(r["Circuit"]["Location"]["country"], [r["Circuit"]["Location"]["country"][:3].lower()])
    f1_round = int(r["round"])
    # r1 sprint, r2 feature (or the first of two), r3 the second feature race
    kind, race = ("sprint", 1) if session_id == "sprint" else ("feature", 3 if session_id == "race3" else 2)
    hits = [d for d in docs if d["cc"] in ccs and d["kind"] == kind and d["race"] == race
            and abs(d["round"] - f1_round) <= 2]
    if not hits:
        return []
    best_round = min({d["round"] for d in hits}, key=lambda n: abs(n - f1_round))
    hits = [d for d in hits if d["round"] == best_round]
    hits.sort(key=lambda d: (d["doc"] != "sectoranalysis", tuple(-v for v in d["version"])))
    return [(d["url"], d["doc"]) for d in hits]


F3GUIDE = "https://formel3guide.com"


def f3guide_charts(season: int, event_date: str) -> list[str]:
    """Race history charts for the FIA F3 round ending on `event_date`, from the
    formel3guide.com results archive (it keeps the FIA's own timing sheets for every
    round, including those the FIA has since removed). Its event pages are named
    dd-mm-yyyy-venue.html; the charts are the "-rt1.pdf", "-rt2.pdf" ... files."""
    try:
        day = dt.date.fromisoformat(event_date)
    except ValueError:
        return []
    get = lambda path: fetch(F3GUIDE + path).decode("utf-8", "ignore")
    season_pages = [f"/{season}.html"]                      # the running season
    try:
        home = get("/")
        for archive in set(re.findall(r'href="(/\d{4}-\d{4}\.html)"', home)):
            season_pages += re.findall(rf'href="(/[^"]*/saison-{season}\.html)"', get(archive))
    except FetchError:
        pass
    stamps = {(day + dt.timedelta(days=k)).strftime("%d-%m-%Y") for k in (-1, 0, 1)}
    charts: list[str] = []
    for sp in season_pages:
        try:
            html = get(sp)
        except FetchError:
            continue
        for link in sorted(set(re.findall(r'href="([^"]+\.html)"', html))):
            if not any(re.search(rf"(?:^|[/-]){st}-", link) for st in stamps):
                continue
            try:
                page = get(link)
            except FetchError:
                continue
            for href in sorted(set(re.findall(r'href="([^"]+-rt\d\.pdf)"', page, re.I))):
                url = href if href.startswith("http") else F3GUIDE + href
                if url not in charts:
                    charts.append(url)
        if charts:
            break
    return charts


def chart_leader(laps: list[Lap]) -> str | None:
    """Car leading at the end: most laps, then least race time."""
    if not laps:
        return None
    last = max(lp.lap for lp in laps)
    return min((lp for lp in laps if lp.lap == last), key=lambda lp: lp.elapsed_s or 1e12).number


def _split_halves(page) -> list[str]:
    """The analysis prints two drivers side by side: read each half as its own text."""
    mid = page.width / 2
    halves = []
    for box in ((0, 0, mid, page.height), (mid, 0, page.width, page.height)):
        halves.append(page.crop(box).extract_text() or "")
    return halves


def parse_sector_analysis(pdf_bytes: bytes) -> dict[str, dict]:
    """car number -> {"name": str, "laps": [(lap, s1, s2, s3, lap_time or None, clock or None, pit)]}."""
    import pdfplumber
    cars: dict[str, dict] = {}
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for page in pdf.pages:
            for text in _split_halves(page):
                current = None
                for line in text.splitlines():
                    line = line.strip()
                    m = re.match(r"^(\d{1,2})\s+([A-Z][a-zA-Z.'\- ]*?\s[A-Z][A-Z'\- ]+)$", line)
                    if m:
                        current = m.group(1)
                        cars.setdefault(current, {"name": m.group(2).strip(), "laps": []})
                        continue
                    if current is None:
                        continue
                    toks = line.split()
                    if not toks or not re.fullmatch(r"\d{1,3}P?", toks[0]):
                        continue
                    lap, pit = int(toks[0].rstrip("P")), toks[0].endswith("P")
                    rest = toks[1:]
                    if not rest:
                        continue
                    clock = rest[-1] if _CLOCK.match(rest[-1]) else None
                    lap_time = None
                    timed = [t for t in rest if _THREE.match(t)]
                    if clock is None and timed and (":" in rest[-1] or _THREE.match(rest[-1])):
                        lap_time = parse_clock(rest[-1])
                        timed = timed[:-1]
                    secs = [parse_clock(t) for t in timed]
                    if lap == 1 and len(secs) == 2:
                        secs = [None] + secs
                    while len(secs) < 3:
                        secs.append(None)
                    cars[current]["laps"].append((lap, *secs[:3], lap_time, clock, pit))
    return cars


_LAPTIME = re.compile(r"^(?:\d+:)?\d{1,2}\.\d{3}$")


def parse_history_chart(pdf_bytes: bytes) -> dict[str, dict[int, tuple[float, bool]]]:
    """car number -> {lap: (lap time, pitted on that lap)} from a "Race History Chart".

    The chart prints five laps side by side ("LAP n  GAP  TIME"); each row of a column
    is "car [gap | PIT | n LAP(S)] lap-time", the leader without a gap. Words are
    placed into columns by their x position under each "LAP n" header."""
    import pdfplumber
    cars: dict[str, dict[int, tuple[float, bool]]] = {}
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for page in pdf.pages:
            words = page.extract_words()
            heads = [(w, words[k + 1]) for k, w in enumerate(words[:-1])
                     if w["text"] == "LAP" and words[k + 1]["text"].isdigit()
                     and abs(words[k + 1]["top"] - w["top"]) < 2]
            rows = sorted({round(h["top"]) for h, _ in heads})
            for ri, top in enumerate(rows):
                bottom = rows[ri + 1] if ri + 1 < len(rows) else page.height
                cols = sorted(((h["x0"], int(n["text"])) for h, n in heads if round(h["top"]) == top))
                for ci, (x0, lap) in enumerate(cols):
                    x1 = cols[ci + 1][0] if ci + 1 < len(cols) else page.width
                    cell = [w for w in words if top + 4 < w["top"] < bottom - 2 and x0 - 4 <= w["x0"] < x1 - 4]
                    lines: dict[int, list] = {}
                    for w in cell:
                        lines.setdefault(round(w["top"]), []).append(w)
                    for ln in lines.values():
                        toks = [w["text"] for w in sorted(ln, key=lambda w: w["x0"])]
                        if len(toks) < 2 or not toks[0].isdigit() or not _LAPTIME.match(toks[-1]):
                            continue
                        t = parse_clock(toks[-1])
                        if t:
                            cars.setdefault(toks[0], {})[lap] = (t, "PIT" in toks[1:-1])
    return cars


def laps_from_history(cars: dict[str, dict[int, tuple[float, bool]]]) -> list[Lap]:
    """Lap 1 runs from the start, so race time is the sum of lap times."""
    out: list[Lap] = []
    for num, laps in cars.items():
        elapsed = 0.0
        for lap in sorted(laps):
            if lap != (out[-1].lap + 1 if out and out[-1].number == num else 1):
                break   # a gap in the chart: stop rather than misplace later laps
            t, pit = laps[lap]
            elapsed += t
            out.append(Lap(number=num, lap=lap, time_s=round(t, 3), sectors=None, pit=pit,
                           elapsed_s=round(elapsed, 3)))
    return out


def parse_lap_analysis(pdf_bytes: bytes) -> dict[str, dict[int, tuple[float | None, str | None, bool]]]:
    """car -> {lap: (lap time, crossing clock for lap 1, pit)} from a "Lap Analysis".

    Three drivers sit side by side, each over two (LAP, TIME) column pairs; lap 1
    gives the time of day it ended instead of a lap time."""
    import pdfplumber
    cars: dict[str, dict[int, tuple[float | None, str | None, bool]]] = {}
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for page in pdf.pages:
            w = page.width
            for k in range(3):
                text = page.crop((k * w / 3, 0, (k + 1) * w / 3, page.height)).extract_text() or ""
                current = None
                for line in text.splitlines():
                    toks = line.split()
                    if len(toks) >= 3 and toks[0].isdigit() and toks[1][:1].isupper() and toks[1].isalpha() \
                            and not _LAPTIME.match(toks[1]):
                        current = toks[0]
                        continue
                    if current is None:
                        continue
                    j = 0
                    while j < len(toks) - 1:
                        if toks[j].isdigit():
                            lap, val = int(toks[j]), toks[j + 1]
                            pit = j + 2 < len(toks) and toks[j + 2] == "P"
                            if _CLOCK.match(val):
                                cars.setdefault(current, {})[lap] = (None, val, pit)
                            elif _LAPTIME.match(val):
                                cars.setdefault(current, {})[lap] = (parse_clock(val), None, pit)
                            j += 3 if pit else 2
                        else:
                            j += 1
    return cars


def laps_from_lap_analysis(cars: dict[str, dict[int, tuple[float | None, str | None, bool]]]) -> list[Lap]:
    """Race time from lap 1's crossing clock (to the second) and the lap times after it;
    the start is estimated as the first crossing minus a standing-start lap."""
    def secs(clock: str) -> float:
        h, m, s_ = (int(x) for x in clock.split(":"))
        return h * 3600 + m * 60 + s_
    firsts = {c: secs(v[1][1]) for c, v in cars.items() if 1 in v and v[1][1]}
    if not firsts:
        return []
    lap2 = sorted(v[2][0] for v in cars.values() if 2 in v and v[2][0])
    typical = lap2[len(lap2) // 2] if lap2 else 90.0
    start = min(firsts.values()) - typical * 1.08
    out: list[Lap] = []
    for car, laps in cars.items():
        if car not in firsts:
            continue
        elapsed = firsts[car] - start
        for n in sorted(laps):
            t, _clock, pit = laps[n]
            if n == 1:
                t = elapsed
            elif t is None or n != out[-1].lap + 1:
                break
            else:
                elapsed += t
            out.append(Lap(number=car, lap=n, time_s=round(t, 3), sectors=None, pit=pit, elapsed_s=round(elapsed, 3)))
    return out


def to_laps(cars: dict[str, dict]) -> list[Lap]:
    """Rebuild race time from lap 1's crossing clock and the lap times after it."""
    def secs_of(clock: str) -> float:
        h, m, s = (int(x) for x in clock.split(":"))
        return h * 3600 + m * 60 + s

    firsts = {}
    for num, c in cars.items():
        l1 = next((r for r in c["laps"] if r[0] == 1 and r[5]), None)
        if l1:
            firsts[num] = (secs_of(l1[5]), (l1[2] or 0) + (l1[3] or 0))
    if not firsts:
        return []
    lap2 = sorted(r[1] for c in cars.values() for r in c["laps"] if r[0] == 2 and r[1])
    s1 = lap2[len(lap2) // 2] if lap2 else 30.0
    # Start = earliest crossing minus the leader's lap: its sectors 2-3 plus a standing-start first sector.
    start = min(t - (s23 + s1 * 1.15) for t, s23 in firsts.values())
    out: list[Lap] = []
    for num, c in cars.items():
        if num not in firsts:
            continue
        elapsed = firsts[num][0] - start
        rows = sorted(c["laps"])
        for lap, a, b, cc, lt, clock, pit in rows:
            if lap == 1:
                t = elapsed
            else:
                if lt is None:
                    break
                t = lt
                elapsed += lt
            sectors = [a, b, cc] if lap > 1 else None
            out.append(Lap(number=num, lap=lap, time_s=round(t, 3), sectors=sectors, pit=pit,
                           elapsed_s=round(elapsed, 3)))
    return out


class FiaTimingAdapter(Adapter):
    """Wikipedia results for F2/F3 plus laps from the FIA sector analysis PDFs."""

    def __init__(self, base: Adapter, series: str):
        self.base, self.series = base, series
        self.info = base.info
        self.info.capabilities.laps = True
        self.info.capabilities.sectors = True
        # 8: approximate replays; 7: formel3guide, two-feature weekends. Its own number, so a
        # change to how the season article is read doesn't refetch every timing sheet.
        self.version = 8
        self._weekends: dict[int, list[dict]] = {}
        self._docs: dict[int, list[dict]] = {}
        self._f3guide: dict[tuple[int, str], list[str]] = {}
        self._rounds: dict[int, list[tuple[str, list[dict]]]] = {}

    def calendar(self, season: int) -> list[Event]:
        return self.base.calendar(season)

    def upcoming(self, season: int) -> list[dict]:
        return self.base.upcoming(season)

    def standings(self, season: int) -> dict | None:
        return self.base.standings(season)

    def session(self, season: int, event: Event, ref: SessionRef) -> SessionData:
        data = self.base.session(season, event, ref)
        if ref.type not in (SessionType.RACE, SessionType.SPRINT) or not event.date:
            return data
        try:
            if season not in self._weekends:
                self._weekends[season] = _f1_weekends(season)
            if season not in self._docs:
                try:
                    self._docs[season] = document_index(self.series, season)
                except Exception as e:  # noqa: BLE001 - the guessed names still work
                    print(f"[{self.series} {season}] FIA event pages unavailable: {e}")
                    self._docs[season] = []
            urls = indexed_urls(self._docs[season], season, event.date, ref.id, self._weekends[season])
            guessed = candidate_urls(season, event.date, self.series, ref.id, self._weekends[season])
            urls += [(u, "sectoranalysis") for u in guessed if u not in {x for x, _ in urls}]
            urls += [(u.replace("sectoranalysis", "historychart"), "historychart") for u in guessed]
            known = {r.number for r in data.results}
            for url, doc in urls:
                try:
                    pdf = fetch(url)
                except FetchError:
                    continue
                if not pdf.startswith(b"%PDF"):
                    continue
                if doc == "sectoranalysis":
                    laps = [lp for lp in to_laps(parse_sector_analysis(pdf)) if lp.number in known]
                    note = ("Laps from the FIA sector analysis. Lap 1 is rebuilt from crossing times "
                            "to the nearest second; the race start is estimated.")
                else:
                    laps = [lp for lp in laps_from_history(parse_history_chart(pdf)) if lp.number in known]
                    note = "Laps from the FIA race history chart (lap times only, no sectors)."
                # A document from the wrong race would share few car numbers with the results.
                if laps and len({lp.number for lp in laps}) >= 0.5 * len(known):
                    data.laps, data.sector_count = laps, (3 if doc == "sectoranalysis" else None)
                    data.source_urls = list(data.source_urls or []) + [url]
                    data.notes = list(data.notes or []) + [note]
                    break
            if not data.laps and self.series == "f3":
                self._from_f3guide(season, event, ref, data, known)
        except Exception as e:  # noqa: BLE001 - results stand on their own
            print(f"[{self.series} {season} {event.id}] FIA timing unavailable: {e}")
        if not data.laps:
            try:
                self._approximate(season, event, ref, data)
            except Exception as e:  # noqa: BLE001
                print(f"[{self.series} {season} {event.id}] no approximate replay: {e}")
        return data

    def _round_tables(self, season: int) -> list[tuple[str, list[dict]]]:
        """(article title, classification rows) for every race of the season, from the
        Wikipedia round articles the season article links to."""
        if season not in self._rounds:
            from . import wiki_rounds
            from .wikipedia import _page_html
            current = season >= dt.date.today().year
            title = self.base._load(season)[1]["title"]
            page = _page_html(title, season, current)
            tables: list[tuple[str, list[dict]]] = []
            words = "Formula_2" if self.series == "f2" else "Formula_3"
            for t in wiki_rounds.round_titles(page[1] if page else "", words):
                if not t.startswith(str(season)):
                    continue
                html = wiki_rounds._html(t, cache=not current)
                tables += [(t, rows) for rows in wiki_rounds.classifications(html or "")]
            self._rounds[season] = tables
        return self._rounds[season]

    def _approximate(self, season: int, event: Event, ref: SessionRef, data: SessionData) -> None:
        """No timing sheet anywhere: build an approximate replay from the classification
        in the round's Wikipedia article (grid, laps completed, finishing times)."""
        from .. import approx
        order = [r.competitors[0].id for r in sorted((r for r in data.results if r.position),
                                                     key=lambda r: r.position) if r.competitors]
        if len(order) < 5:
            return
        for title, rows in self._round_tables(season):
            top = [r["driver"] for r in rows if r["pos"]][:5]
            if top[:1] != order[:1] or sum(a == b for a, b in zip(top, order[:5])) < 4:
                continue
            by_driver = {r["driver"]: r for r in rows}
            t_win = rows[0]["time_s"]
            entries = []
            for res in data.results:
                row = by_driver.get(res.competitors[0].id) if res.competitors else None
                if not row:
                    continue
                total = row["time_s"] or (t_win + row["gap_s"] if row["gap_s"] is not None else None)
                # the classification's own figures are real: keep them on the result
                res.grid, res.laps = row["grid"] or res.grid, row["laps"]
                if total and res.position:
                    res.time_s, res.gap_s = total, (total - t_win if res.position > 1 else None)
                entries.append(approx.Entry(res.number, row["grid"], row["laps"], total if res.position else None))
            laps = approx.synthesize(entries)
            if laps:
                data.laps, data.sector_count, data.approximate = laps, None, True
                data.source_urls = list(data.source_urls or []) + [
                    "https://en.wikipedia.org/wiki/" + title.replace(" ", "_")]
                data.notes = list(data.notes or []) + [approx.NOTE]
            return

    def _from_f3guide(self, season: int, event: Event, ref: SessionRef, data: SessionData, known: set[str]) -> None:
        """The same FIA history charts, kept by formel3guide.com. Several series can race
        on one weekend and a round can hold three races, so a chart is only used when
        it is an FIA Formula 3 sheet, most of its cars are in the results, and the car
        leading at the end is the race winner."""
        import pdfplumber
        key = (season, event.id)
        if key not in self._f3guide:
            self._f3guide[key] = f3guide_charts(season, event.date)
        winner = next((r.number for r in data.results if r.position == 1), None)
        # The sheet's own title names the race; a penalty can take the win from the car
        # that led at the flag, so the title is the fallback for the leader check.
        title = {"sprint": "Sprint Race History", "race": "Feature Race History", "race2": "Feature Race 1 History",
                 "race3": "Feature Race 2 History"}.get(ref.id.split("|")[0])
        found = []
        for url in self._f3guide[key]:
            try:
                pdf = fetch(url)
            except FetchError:
                continue
            if not pdf.startswith(b"%PDF"):
                continue
            with pdfplumber.open(io.BytesIO(pdf)) as doc:
                first = doc.pages[0].extract_text() or ""
            if "History Chart" not in first or "FORMULA 3" not in first.upper():
                continue
            laps = [lp for lp in laps_from_history(parse_history_chart(pdf)) if lp.number in known]
            if not laps or len({lp.number for lp in laps}) < 0.5 * len(known):
                continue
            by_leader, by_title = chart_leader(laps) == winner, bool(title) and title in first
            if by_leader or by_title:
                found.append((not by_leader, url, laps))
        for _, url, laps in sorted(found, key=lambda x: x[0])[:1]:
            data.laps, data.sector_count = laps, None
            data.source_urls = list(data.source_urls or []) + [url]
            data.notes = list(data.notes or []) + [
                "Laps from the FIA race history chart, as archived by formel3guide.com (lap times only)."]
            return
