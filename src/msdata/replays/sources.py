"""Race classifications by source: each function returns every race it has for a season.

Only sites whose robots.txt and terms allow it are read, and only the figures of the
classification (order, laps, times, grid) are used. Not read: tsl-timing.com (its terms
forbid it), speedcafe.com (robots.txt), supercars.com and btcc.net (bot checks).
"""
from __future__ import annotations

import datetime as dt
import html as htmlmod
import json
import re
import urllib.parse

from ..http import FetchError, fetch
from ..util import parse_clock, slug
from ..wikitable import tables_with_context
from .match import Row, Table

_LAPS_DOWN = re.compile(r"(\d+)\s*laps?\b|\+\s*(\d+)\s*L", re.I)


def clock(text: str) -> float | None:
    """Race times as printed: 1:15'39.871, 57’16.766, 6:01:33.199‡, +4.651, 1 h 02 min..."""
    t = (text or "").strip().replace("’", "'").replace("′", "'").replace("‘", "'").replace("″", "")
    t = re.sub(r"(?<=\d)h(?=\d)", ":", t)                  # 1h02'19.412
    t = re.sub(r"(?<=\d):(\d{3,4})(?!\d)", r".\1", t)       # 48:20:764, +1:349: thousandths, mistyped
    t = re.sub(r"(?<!\d)(\d{1,2})\.(\d\d)\.(\d{3})(?!\d)", r"\1:\2.\3", t)       # 30.01.599
    m = re.match(r"\+?\s*((?:\d+[:'])*\d+(?:\.\d+)?)", t)
    if not m or not re.search(r"[.:']", m.group(1)):
        return None
    if re.match(r"\s*(laps?|L)\b", t[m.end():], re.I):
        return None
    return parse_clock(m.group(1).replace("'", ":"))


def _text(x: str) -> str:
    return re.sub(r"\s+", " ", htmlmod.unescape(re.sub(r"<[^>]+>", " ", x))).strip()


def _html_tables(page: str) -> list[list[list[str]]]:
    page = re.sub(r"<(script|style).*?</\1>", "", page, flags=re.S | re.I)
    return [[[_text(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S)]
             for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", tb, re.S)]
            for tb in re.findall(r"<table.*?</table>", page, re.S)]


def _int(t: str | None) -> int | None:
    m = re.match(r"\s*(\d+)", t or "")
    return int(m.group(1)) if m else None


def _total(text: str, winner: float | None, first: bool) -> float | None:
    """A time column holds the winner's race time, then gaps ("+4.6", "4.6") or totals."""
    v = clock(text)
    if v is None or first:
        return v
    if winner is None:
        return None
    if text.strip().startswith("+") or v < 0.5 * winner:
        return winner + v
    return v


# --- Wikipedia round articles -------------------------------------------------------
_ROUND_LINK = {
    "formula-e": r"_ePrix(?:_\([^)]*\))?$",
    "dtm": r"_DTM_round$",
    "supercars": r"_(?:Super\w*|SuperSprint|SuperNight|500|1000|400|440|300|Triple_Crown|Grand_Final|Enduro|Sprint"
                 r"|Challenge|\w*_SuperNight)$",
    "wec": r"(?:Hours_of_|1000_Miles|1812_km|Lone_Star_Le_Mans)",
}


def wiki_rounds(series: str, season: int, season_html: str) -> list[Table]:
    current = season >= dt.date.today().year
    titles: list[str] = []
    for m in re.finditer(r'href="/wiki/([^"#:]*)"', season_html):
        t = urllib.parse.unquote(m.group(1))
        if re.match(r"(?:19|20)\d\d_", t) and re.search(_ROUND_LINK[series], t) and t not in titles:
            # Formula E and the like run over the new year: the season's links are to either year.
            if int(t[:4]) in (season, season - 1) and (series == "formula-e" or int(t[:4]) == season):
                titles.append(t)
    from ..adapters.wikipedia import _page_html
    out = []
    for t in titles:
        page = _page_html(t.replace("_", " "), season, current)
        if page:
            url = "https://en.wikipedia.org/wiki/" + urllib.parse.quote(t)
            out += [Table(url, t.replace("_", " "), rows) for rows in wiki_tables(page[1])]
    return out


def wiki_tables(html: str) -> list[list[Row]]:
    """Every race classification of a round article."""
    out = []
    for path, t in tables_with_context(html):
        where = " ".join(path).lower()
        if len(t) < 6 or "qualif" in where or "practice" in where:
            continue
        head = [c.text.strip().lower() for c in t[0]]

        def col(*names):
            return next((i for i, h in enumerate(head) if h.startswith(names)), None)
        ci = {"pos": col("pos"), "no": col("no", "#", "car no"), "driver": col("driver"), "laps": col("laps", "lap"),
              "time": col("time", "gap"), "grid": col("grid", "start")}
        if None in (ci["pos"], ci["driver"], ci["laps"], ci["time"]):
            continue
        rows, winner, seen = [], None, set()
        for r in t[1:]:
            if len(r) <= max(v for v in ci.values() if v is not None):
                continue
            names = [slug(re.sub(r"\[.*?\]|\(.*?\)", "", n)) for n in (r[ci["driver"]].lines or [r[ci["driver"]].text]) if n.strip()]
            num = r[ci["no"]].text.strip() if ci["no"] is not None else ""
            num = re.sub(r"\[.*?\]", "", num).strip()
            laps = _int(r[ci["laps"]].text)
            key = num or (names[0] if names else "")
            if laps is None or not key or key in seen:
                continue
            seen.add(key)
            text = r[ci["time"]].text.strip()
            total = _total(text, winner, winner is None)
            if winner is None:
                winner = total
            down = _LAPS_DOWN.search(text)
            pos = _int(r[ci["pos"]].text)
            rows.append(Row(number=num, driver=names[0] if len(names) == 1 else "", pos=pos, laps=laps, time_s=total,
                            grid=_int(r[ci["grid"]].text) if ci["grid"] is not None else None,
                            finished=pos is not None and (total is not None or bool(down) or not re.search(r"[a-z]{4}", text.lower()))))
        if len(rows) >= 6 and winner and winner > 300:
            out.append(rows)
    return out


# --- touringcars.net (BTCC) -----------------------------------------------------------
_TC = "https://www.touringcars.net/database/"


def touringcars(series: str, season: int) -> list[Table]:
    page = fetch(f"{_TC}season.php?series=BTCC&year={season}", body_of_404=True).decode("utf-8", "replace")
    ids = list(dict.fromkeys(re.findall(r"race\.php\?id=(\d+)", page)))
    out = []
    for i in ids:
        try:
            html = fetch(f"{_TC}race.php?id={i}", body_of_404=True).decode("utf-8", "replace")
        except FetchError:
            continue
        title, rows = touringcars_race(html)
        if rows and str(season) in title:
            out.append(Table(f"{_TC}race.php?id={i}", title, rows, "Classification from the TouringCars.Net database."))
    return out


def touringcars_race(html: str) -> tuple[str, list[Row]]:
    m = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S)
    title = _text(m.group(1)) if m else ""
    rows, winner = [], None
    for part in re.split(r"<div class=['\"]tb-row['\"]>", html)[1:]:
        def cell(name):
            c = re.search(rf"<div class=['\"]column {name}['\"][^>]*>(.*?)</div>", part, re.S)
            return _text(c.group(1)) if c else ""
        num, laps = cell("nr"), _int(cell("laps"))
        if not num:
            continue
        d = re.search(r"<div class=['\"]column driver['\"].*?driver\.php[^>]*>(.*?)</a>", part, re.S)
        text, pos = cell("time"), _int(cell("pos"))
        total = _total(text, winner, winner is None)
        if winner is None:
            winner = total
        rows.append(Row(number=num, driver=slug(_text(d.group(1))) if d else "", pos=pos, laps=laps or 0, time_s=total,
                        grid=_int(cell("gd")), finished=pos is not None))
    return title, rows


# --- f1academy.com ----------------------------------------------------------------------
def f1academy(series: str, season: int) -> list[Table]:
    base = "https://www.f1academy.com/Racing-Series/Results"

    def load(rid: int):
        page = fetch(f"{base}?raceid={rid}").decode("utf-8", "replace")
        m = re.search(r'__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
        p = json.loads(m.group(1))["props"]["pageProps"] if m else {}
        return p.get("pageData") or p
    ids = _f1a_ids(load, season)
    out = []
    for rid in ids:
        try:
            p = load(rid)
        except (FetchError, ValueError, KeyError):
            continue
        for ses in p.get("SessionResults") or []:
            rows = f1academy_rows(ses)
            if rows:
                out.append(Table(f"{base}?raceid={rid}", f"{p.get('CountryName')} {ses.get('SessionName')}", rows,
                                 "Classification from f1academy.com."))
    return out


def _f1a_ids(load, season: int) -> list[int]:
    """Every page lists its season's races; race ids grow with time, 28 being 2026's last."""
    for rid in ({2023: [2, 1, 3], 2024: [10, 9, 11, 12], 2025: [17, 16, 18], 2026: [24, 22, 25]}.get(season)
                or range(28 + 7 * (season - 2027), 45 + 7 * (season - 2027), 2)):
        try:
            p = load(rid)
        except (FetchError, ValueError, KeyError):
            continue
        if str(p.get("SeasonName", "")).startswith(str(season)):
            return [r["RaceId"] for r in p.get("SeasonRaces") or []]
    return []


def f1academy_rows(ses: dict) -> list[Row]:
    if ses.get("SessionType") != "RESULT" and not re.match(r"(?i)(race|feature|reverse|opening)", ses.get("SessionName") or ""):
        return []
    rows, lead = [], None
    for r in ses.get("Results") or []:
        laps = r.get("LapsCompleted")
        text = str(r.get("TimeOrFinishReason") or "")
        total = clock(text)
        lead = lead or laps
        ok = total is not None and r.get("FinishPosition") is not None and not r.get("ResultStatus")
        rows.append(Row(number=str(r.get("CarNumber")), driver=slug(f"{r.get('DriverForename', '')} {r.get('DriverSurname', '')}"),
                        pos=r.get("FinishPosition"), laps=laps, time_s=total if ok and laps == lead else None, finished=ok))
    return rows if len(rows) >= 6 and rows[0].time_s else []


# --- superformula.net --------------------------------------------------------------------
def superformula(series: str, season: int) -> list[Table]:
    base = "https://superformula.net/sf3/"
    page = fetch(f"{base}race_taxonomy/{season}/").decode("utf-8", "replace")
    out = superformula_scans(season)
    for i in list(dict.fromkeys(re.findall(r"/sf3/race/(\d+)/", page))):
        try:
            html = fetch(f"{base}race/{i}/").decode("utf-8", "replace")
        except FetchError:
            continue
        m = re.search(r"<title>([^<|｜]*)", html)
        title = _text(m.group(1)) if m else i
        if "test" in title.lower():
            continue
        out += [Table(f"{base}race/{i}/", title, rows, "Classification from superformula.net; the grid is the qualifying order.")
                for rows in superformula_rows(html)]
    return out


def superformula_scans(season: int) -> list[Table]:
    """Races whose result was only published as a scanned sheet (2022, one of 2023),
    read once and kept with the code."""
    from pathlib import Path
    data = json.loads((Path(__file__).parent / "data" / "super-formula-results.json").read_text())
    out = []
    for r in data["races"]:
        if r["season"] != season:
            continue
        lead = r["rows"][0][1]
        rows = [Row(number=n, pos=i, laps=laps, time_s=r["time_s"] + gap if gap is not None else None,
                    finished=laps >= 0.9 * lead)
                for i, (n, laps, gap) in enumerate(r["rows"], start=1)]
        out.append(Table(r["url"], r["title"], rows, "Classification from the circuit's result sheet."))
    return out


def superformula_rows(html: str) -> list[list[Row]]:
    """The headings change from year to year ("Laps | Time", "Lap | Total Time",
    "Laps | TotalTime"); a race table has the laps right before the race time."""
    out, slot = [], {}
    for t in _html_tables(html):
        if len(t) < 8:
            continue
        head = [re.sub(r"\s+", "", h.lower()) for h in t[0]]
        if "q1" in head and "driver" in head:                # qualifying: the grid of the next race
            cn = head.index("no.") if "no." in head else 1
            slot = {r[cn]: i for i, r in enumerate((r for r in t[1:] if len(r) > cn and re.match(r"\d", r[cn])), start=1)}
            continue
        ct = next((i for i, h in enumerate(head) if h in ("time", "totaltime") and i and head[i - 1] in ("laps", "lap")), None)
        if ct is None:
            continue
        cn = head.index("no.") if "no." in head else 1        # one 2023 page leaves the heading empty
        rows, winner = [], None
        for r in t[1:]:
            if len(r) <= max(cn, ct) or not re.match(r"\d", r[cn]):
                continue
            pos, total = _int(r[0]), _total(r[ct], winner, winner is None)
            if winner is None:
                winner = total
            rows.append(Row(number=r[cn], pos=pos, laps=_int(r[ct - 1]), time_s=total, grid=slot.get(r[cn]), finished=pos is not None))
        if len(rows) >= 8 and winner and winner > 600:
            lead = rows[0].laps
            for r in rows:
                if r.laps != lead:
                    r.time_s = None
            out.append(rows)
            slot = {}
    return out


# --- gt-world-challenge-europe.com ----------------------------------------------------------
_GT = "https://www.gt-world-challenge-europe.com/results"
_AFTER = re.compile(r"after\s*(?:(\d+(?:\.\d+)?)\s*h(?:ours?|rs?)?)\s*(\d+)?", re.I)


def _options(page: str, name: str) -> list[tuple[str, str]]:
    m = re.search(rf'id="{name}".*?</select>', page, re.S)
    return [(v, _text(t)) for v, t in re.findall(r'<option value="(\d+)"[^>]*>([^<]*)', m.group(0))] if m else []


def gtwc(series: str, season: int) -> list[Table]:
    def load(**q):
        return fetch(f"{_GT}?{urllib.parse.urlencode({f'filter_{k}_id': v for k, v in q.items()})}").decode("utf-8", "replace")
    sid = season - 2000                                   # 2025 is season 25 (from 2021 on)
    page = load(season=sid)
    if f">{season}<" not in page.replace(" ", ""):
        return []
    out = []
    for mid, meeting in _options(page, "filter_meeting_id"):
        if mid == "0" or "test" in meeting.lower():
            continue
        sessions = _options(load(season=sid, meeting=mid), "filter_race_id")

        def rows_of(rid):
            tabs = [t for t in _html_tables(load(season=sid, meeting=mid, race=rid)) if t and "Laps" in t[0]]
            return gtwc_rows(tabs[0]) if tabs else []
        quali = {n: r for r, n in sessions if re.search(r"qualif|pole", n, re.I) and not re.search(r"pre-?qual", n, re.I)}
        for rid, name in sessions:
            if not re.fullmatch(r"(?i)(main )?race(\s*\d)?", name.strip()):
                continue
            try:
                rows = rows_of(rid)
                after = [(_hours(n), rows_of(r)) for r, n in sessions if name.lower() in n.lower() and _hours(n)]
                gridname = next((q for q in quali if re.search(rf"\b{(name.strip()[-1:] if name.strip()[-1:].isdigit() else 'x')}$", q)),
                                None) or next((q for q in quali if re.search(r"combined|superpole", q, re.I)), None)
                grid = rows_of(quali[gridname]) if gridname else []
            except FetchError:
                continue
            table = gtwc_table(rows, after, grid)
            if table:
                out.append(Table(f"{_GT}?filter_season_id={sid}&filter_meeting_id={mid}&filter_race_id={rid}",
                                 f"{meeting} {name}", table,
                                 "Classification from gt-world-challenge-europe.com. The winner's race time is the "
                                 "scheduled length; the grid is the qualifying order.",
                                 meeting=meeting, race=name.strip()))
    return out


def _hours(name: str) -> float | None:
    m = _AFTER.search(name)
    return float(m.group(1)) + (int(m.group(2)) / 60 if m.group(2) else 0) if m else None


def gtwc_rows(t: list[list[str]]) -> list[dict]:
    head = [h.lower() for h in t[0]]
    c = {k: head.index(k) for k in ("pos", "car #", "laps", "time", "gap", "drivers", "team", "car") if k in head}
    out = []
    for r in t[1:]:
        if len(r) < len(head) or not r[c["car #"]]:
            continue
        gap = r[c["gap"]] if "gap" in c else ""
        out.append({"pos": _int(r[c["pos"]]), "number": r[c["car #"]], "laps": _int(r[c["laps"]]), "best": clock(r[c["time"]]),
                    "gap": clock(gap) if not gap.startswith("-") else None,
                    "names": [n.strip() for n in r[c["drivers"]].split(",") if n.strip()] if "drivers" in c else [],
                    "team": r[c["team"]] if "team" in c else "", "car": r[c["car"]] if "car" in c else ""})
    return out


def gtwc_table(rows: list[dict], after: list[tuple[float, list[dict]]], grid: list[dict]) -> list[Row]:
    """The site gives laps and gaps but not the winner's race time: these are timed races,
    so it is the scheduled length (1, 3, 6 or 24 h), the shortest the laps fit in."""
    done = [r for r in rows if r["pos"] and r["laps"]]
    bests = sorted(r["best"] for r in done if r["best"])
    if len(done) < 6 or not bests:
        return []
    lead = done[0]["laps"]
    least = lead * bests[0]
    length = next((h * 3600.0 for h in (1, 3, 6, 24) if least <= h * 3600 * 1.02), least * 1.05)
    slot = {r["number"]: i for i, r in enumerate((g for g in grid if g["best"]), start=1)}
    marks: dict[str, list[tuple[int, float]]] = {}
    for hours, table in sorted(after, key=lambda x: x[0]):
        ran = [r for r in table if r["laps"]]
        if not ran or hours * 3600 >= length:
            continue
        for r in ran:
            if r["laps"] == ran[0]["laps"] and (r["gap"] is not None or r is ran[0]):
                marks.setdefault(r["number"], []).append((r["laps"], hours * 3600 + (r["gap"] or 0.0)))
            elif ran[0]["laps"] - r["laps"] <= 0.25 * ran[0]["laps"]:
                marks.setdefault(r["number"], []).append((r["laps"], hours * 3600 + 5.0))
    out = []
    for r in rows:
        fin = bool(r["pos"])
        same = fin and r["laps"] == lead
        out.append(Row(number=r["number"], pos=r["pos"], laps=r["laps"] or 0,
                       time_s=length + (r["gap"] or 0.0) if same and (r["gap"] is not None or r is done[0]) else None,
                       grid=slot.get(r["number"]), finished=fin, marks=marks.get(r["number"], []),
                       names=r["names"], team=r["team"], car=r["car"]))
    return out


# --- speedsport-magazine.com: finishing order and starting grid, no laps or times ------
_SPEEDSPORT = {"dtm": "dtm-german-touringcar-masters", "supercars": "australian-supercars",
               "super-formula": "japanese-super-formula"}


def speedsport_rows(page: str) -> list[Row]:
    """The finishing order, each car with its place on the starting grid."""
    def cars(title: str) -> list[tuple[str, str]]:
        i = page.find(title)
        if i < 0:
            return []
        out = []
        for tr in re.findall(r"<tr.*?</tr>", page[i:page.find("</table>", i)], re.S):
            n, d = re.search(r"__nr\">\s*#(\w+)", tr), re.search(r'href="/drivers/([^"/]+)"', tr)
            if n:
                out.append((n.group(1), d.group(1) if d else ""))
        return out
    start = {n: i for i, (n, _) in enumerate(cars("Starting grid"), 1)}
    return [Row(number=n, driver=d, pos=i, grid=start.get(n)) for i, (n, d) in enumerate(cars("Finishers"), 1)]


def speedsport(series: str, season: int) -> list[Table]:
    base = "https://www.speedsport-magazine.com"
    root = f"/motorsport/{_SPEEDSPORT[series]}/{season}"
    page = fetch(base + root, cache=season < dt.date.today().year).decode("utf-8", "replace")
    out = []
    for link in dict.fromkeys(re.findall(rf'href="({re.escape(root)}/results/\d+-[^"]+)"', page)):
        try:
            rows = speedsport_rows(fetch(base + link).decode("utf-8", "replace"))
        except FetchError:
            continue
        if len(rows) >= 6 and any(r.grid for r in rows):
            out.append(Table(base + link, link.rsplit("/", 1)[-1], rows, "Starting grid: Speedsport Magazine."))
    return out
