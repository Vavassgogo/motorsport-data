"""Results for series with no open data feed, read from each season's English
Wikipedia article (text under CC BY-SA 4.0; credit is given in index.json).

Almost every championship article has the same three tables:
  * an entry list   (team, car number, drivers)
  * a calendar      (round, circuit, race dates)
  * a drivers' standings matrix: one row per driver, one column per race, each
    cell a finishing position or Ret / DSQ / DNS / NC, with P (pole) and
    F (fastest lap) markers and † for "retired but classified".
That matrix is a full set of finishing orders, which is all the predictor needs.
Grids, lap times and retirement causes are not available from this source.

Multi-class series (WEC, IMSA, ELMS, Asian LMS) have one drivers' matrix per
class; crews are rebuilt by grouping the rows that share a position cell.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import urllib.parse
from dataclasses import dataclass, field

from ..http import FetchError, fetch
from ..schema import (Capabilities, Circuit, Competitor, Event, Result, SeriesInfo, SessionData,
                      SessionRef, SessionType, Status)
from ..util import slug
from ..wikitable import Cell, tables_with_context
from .base import Adapter

API = "https://en.wikipedia.org/w/api.php"


@dataclass
class WikiSeries:
    id: str
    name: str
    titles: list[str]                     # candidate article titles; {y} = season, {p} = previous year, {s} = yy
    vehicle: str = "car"
    spec: bool = False
    multiclass: bool = False
    labels: dict[str, tuple[str, SessionType]] = field(default_factory=dict)  # race label -> session
    straddles: bool = False               # winter series named "2024–25": season key = end year
    codrivers: bool = False               # endurance rounds list the co-driver on a row of their own
    first_season: int = 2022


SERIES: list[WikiSeries] = [
    WikiSeries("f2", "FIA Formula 2", ["{y} Formula 2 Championship", "{y} FIA Formula 2 Championship"],
               spec=True, labels={"SR": ("sprint", SessionType.SPRINT), "FR": ("race", SessionType.RACE)}),
    WikiSeries("f3", "FIA Formula 3", ["{y} Formula 3 Championship", "{y} FIA Formula 3 Championship"],
               spec=True, labels={"SR": ("sprint", SessionType.SPRINT), "FR": ("race", SessionType.RACE)}),
    WikiSeries("f1-academy", "F1 Academy", ["{y} F1 Academy season"], spec=True,
               labels={"R1": ("race1", SessionType.RACE), "R2": ("race2", SessionType.RACE),
                       "R3": ("race3", SessionType.RACE)}, first_season=2023),
    WikiSeries("indycar", "IndyCar Series", ["{y} IndyCar Series"], spec=True),
    WikiSeries("formula-e", "Formula E", ["{p}–{s} Formula E World Championship"], straddles=True),
    WikiSeries("super-formula", "Super Formula", ["{y} Super Formula Championship"], spec=True),
    WikiSeries("wec", "FIA World Endurance Championship", ["{y} FIA World Endurance Championship"],
               multiclass=True),
    WikiSeries("imsa", "IMSA SportsCar Championship", ["{y} IMSA SportsCar Championship"], multiclass=True),
    WikiSeries("elms", "European Le Mans Series", ["{y} European Le Mans Series"], multiclass=True),
    WikiSeries("alms", "Asian Le Mans Series", ["{p}–{s} Asian Le Mans Series", "{y} Asian Le Mans Series"],
               multiclass=True, straddles=True),
    WikiSeries("supercars", "Supercars Championship", ["{y} Supercars Championship"], codrivers=True),
    WikiSeries("btcc", "British Touring Car Championship", ["{y} British Touring Car Championship"]),
    WikiSeries("dtm", "DTM", ["{y} Deutsche Tourenwagen Masters", "{y} DTM"]),
    WikiSeries("gtwc-europe", "GT World Challenge Europe", ["{y} GT World Challenge Europe"], multiclass=True),
    # Timed from Al Kamel while its public site lists them; results from here when it doesn't.
    WikiSeries("f4-spain", "F4 Spanish Championship", ["{y} F4 Spanish Championship"], spec=True, first_season=2024),
    WikiSeries("eurocup-3", "Eurocup-3", ["{y} Eurocup-3 season"], spec=True, first_season=2024),
]

# Series whose results come from their own feeds: only the championship tables are read
# from their articles (official points, with every bonus, drop and penalty in them).
STANDINGS_ONLY: list[WikiSeries] = [
    WikiSeries("motogp", "MotoGP", ["{y} MotoGP World Championship"], vehicle="bike"),
    WikiSeries("moto2", "Moto2", ["{y} Moto2 World Championship"], vehicle="bike"),
    WikiSeries("moto3", "Moto3", ["{y} Moto3 World Championship"], vehicle="bike"),
    WikiSeries("motoe", "MotoE", ["{y} MotoE World Championship", "{y} MotoE World Cup"], vehicle="bike"),
    WikiSeries("nascar-cup", "NASCAR Cup Series", ["{y} NASCAR Cup Series"]),
    WikiSeries("nascar-oreilly", "NASCAR O'Reilly Auto Parts Series",
               ["{y} NASCAR O'Reilly Auto Parts Series", "{y} NASCAR Xfinity Series"]),
    WikiSeries("nascar-truck", "NASCAR Truck Series",
               ["{y} NASCAR Craftsman Truck Series", "{y} NASCAR Camping World Truck Series"]),
    WikiSeries("imsa-mpc", "IMSA Michelin Pilot Challenge", ["{y} Michelin Pilot Challenge"], multiclass=True),
]

_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september",
     "october", "november", "december"], start=1)}
_DATE = re.compile(r"(\d{1,2})\s*(?:[–-]\s*(\d{1,2})\s*)?([A-Z][a-z]+)|([A-Z][a-z]+)\s+(\d{1,2})(?:\s*[–-]\s*(\d{1,2})\b)?")
_NON_RESULT = {"", "—", "–", "-"}


_PAGES: dict[str, tuple[str, str] | None] = {}      # one fetch per article per run


def _page_html(title: str, season: int, current: bool) -> tuple[str, str] | None:
    if title in _PAGES:
        return _PAGES[title]
    q = urllib.parse.urlencode({"action": "parse", "page": title, "redirects": 1, "prop": "text",
                                "format": "json", "formatversion": 2})
    try:
        # Patient retries: the API answers 429 for a while when many articles are read in a row.
        d = json.loads(fetch(f"{API}?{q}", cache=not current, retries=6))
    except FetchError as e:
        if not str(e).startswith("404"):
            print(f"[wikipedia] {title}: {e}")      # a failed download, not a missing article
        return None
    _PAGES[title] = None if "error" in d else (d["parse"]["title"], d["parse"]["text"])
    return _PAGES[title]


def _parse_date(text: str, year: int) -> str | None:
    m = None
    for m in _DATE.finditer(text):
        pass                                   # last date in the cell is the race day
    if not m:
        return None
    # "20–22 February": the meeting ends, and the race is run, on the last day.
    day, month = (m.group(2) or m.group(1), m.group(3)) if m.group(1) else (m.group(6) or m.group(5), m.group(4))
    mon = _MONTHS.get(month.lower())
    if not mon:
        return None
    try:
        return dt.date(year, mon, int(day)).isoformat()
    except ValueError:
        return None


def _header_rows(t: list[list[Cell]]) -> int:
    n = 0
    for row in t:
        if row and all(c.header for c in row[:2]) and not (row[0].text.isdigit() and not row[0].header):
            n += 1
        else:
            break
    return n


def _is_driver_matrix(t: list[list[Cell]]) -> bool:
    if len(t) < 3 or len(t[0]) < 4:
        return False
    a, b = t[0][0].text.lower(), t[0][1].text.lower()
    return a.startswith("pos") and b.startswith(("driver", "rider"))


_NOT_A_RACE = {"Pen", "Penalty", "Penalties", "Bonus", "Drop", "Dropped"}      # "PEN" would be a circuit
_DETAIL_COLS = {"bike", "constructor", "manufacturer", "chassis", "engine", "class", "nat", "nat.", "car", "make"}
_NUMBER_COLS = {"no.", "no", "#", "car no.", "number"}


def _points(text: str) -> float | None:
    """'153', '153 (160)', '1,234', '45½' -> the championship total; None for '–'."""
    t = re.sub(r"\[.*?\]", "", text).replace(",", "").replace("½", ".5").strip()
    m = re.match(r"\d+(?:\.\d+)?", t)
    return float(m.group()) if m else None


def _clean_name(n: str) -> str:
    n = re.sub(r"\s*\((?:[A-Z]{1,3}|R|G)\)$", "", re.sub(r"\[.*?\]", "", n)).strip()
    # "Dennis Hauger RY": rookie (R), rookie of the year (RY) and past-winner (W) marks
    return re.sub(r"(?:\s+(?:RY|R|Y|W))+$", "", n).strip()


def _rounds(text: str) -> set[int] | None:
    """'1–5, 7' -> {1, 2, 3, 4, 5, 7}; 'All' (or anything without a number) -> None."""
    out: set[int] = set()
    for a, b in re.findall(r"(\d+)(?:\s*[–-]\s*(\d+))?", re.sub(r"\[.*?\]", "", text)):
        lo, hi = int(a), int(b or a)
        if lo <= hi <= 60:
            out.update(range(lo, hi + 1))
    return out or None


def _same_person(a: str, b: str) -> bool:
    """'Ben Barker' / 'Benjamin Barker': same surname, same first initial."""
    x, y = slug(a).split("-"), slug(b).split("-")
    return bool(x and y) and x[-1] == y[-1] and x[0][:1] == y[0][:1]


def pick_entry(entries: dict[str, list[dict]], names: list[str], rnd: int, round_series: str = "") -> dict:
    """The car a crew drove in one round. A driver entered in two cars over the season
    (a mid-season move, or one car per cup) gets the one whose rounds cover this round."""
    cands: list[dict] = []
    for n in names:
        cands = entries.get(n) or next((v for k, v in entries.items() if _same_person(k, n)), [])
        if cands:
            break
    if not cands:
        return {"team": None, "number": None}

    def score(e: dict) -> int:
        if e["rounds"] is not None:
            return 3 if rnd in e["rounds"] else 0
        cup = next((w for w in ("sprint", "endurance") if w in e["scope"]), None)
        if cup and round_series:
            return 2 if cup in round_series.lower() else 0
        return 1
    best = max(cands, key=score)          # max keeps the first of equals
    return best if score(best) else cands[0]


def _car_number(text: str | None) -> str | None:
    t = (text or "").strip()
    return t if re.fullmatch(r"\d{1,3}[A-Za-z]?", t) else None


def team_standings(tabs) -> list[dict]:
    """The teams' (entrants') championship table of a single-class series:
    [{position, team, points}], or nothing when the article has none."""
    for path, t in tabs:
        if len(t) < 3 or len(t[0]) < 3 or "team" not in " ".join(path).lower():
            continue
        if not (t[0][0].text.lower().startswith("pos") and t[0][1].text.lower().startswith(("team", "entrant"))):
            continue
        pc = next((c for c in range(2, len(t[0])) if t[0][c].text.strip().lower().startswith(("points", "pts"))), None)
        if pc is None:
            continue
        out, seen = [], set()
        for row in t[_header_rows(t):]:
            if len(row) <= pc or id(row[1]) in seen or row[1] is row[2]:
                continue
            seen.add(id(row[1]))
            name, pts = _clean_name(row[1].text), _points(row[pc].text)
            if not name or name.lower().startswith(("pos", "team")) or pts is None:
                continue
            pos = re.sub(r"\D", "", row[0].text)
            out.append({"position": int(pos) if pos else None, "team": name, "points": pts})
        if out:
            return out
    return []


def _cell_result(cell: Cell) -> tuple[int | None, Status, bool] | None:
    """-> (position, status, pole) or None when the driver wasn't entered."""
    raw = cell.text.replace("†", " †").strip()
    toks = raw.split()
    if not toks or toks[0] in _NON_RESULT:
        return None
    head = re.sub(r"[*‡§#^~+]", "", toks[0]).upper()   # footnote marks: "1*" is 1st
    pole = any("P" in t for t in toks[1:] if t.isalpha() and t.isupper())
    retired_classified = "†" in toks
    # Superscripts can come out glued to the position: "1FL" = 1st, fastest lap, led.
    glued = re.fullmatch(r"(\d+)([A-Z]{1,4})", head)
    if glued:
        head, pole = glued.group(1), pole or "P" in glued.group(2)
    if head.isdigit():
        return int(head), (Status.DNF_OTHER if retired_classified else Status.FINISHED), pole
    if head in ("RET", "ACC"):
        return None, Status.DNF_OTHER, pole
    if head in ("DSQ", "EX", "EXC", "DQ"):
        return None, Status.DSQ, pole
    if head in ("DNS", "WD", "DNA"):
        return None, Status.DNS, pole
    if head == "DNQ":
        return None, Status.DNQ, pole
    if head == "NC":
        return None, Status.DNF_OTHER, pole
    return None   # C (cancelled), DNP, blank, test/notes


def _class_name(path: list[str], fallback_index: int) -> str:
    """'Hypercar World Endurance Drivers' Championship' -> 'Hypercar'."""
    for h in reversed(path):
        h2 = re.sub(r"(?i)(\bworld endurance\b|\bdrivers'?|\bdriver'?s'?|\bchampionship\b|\bstandings\b|"
                    r"\bendurance\b|\btrophy\b|\bcup\b|\bresults\b|\band\b|\bthe\b|\bfia\b|\bworld\b|"
                    r"\bfor\b|\bof\b|\bin\b|\(.*?\))", " ", h)
        h2 = re.sub(r"\s+", " ", h2).strip(" -–:")
        if h2 and len(h2) <= 20:
            return h2
    return f"class{fallback_index}"


def standings_json(classes: list[dict], url: str) -> dict:
    return {"source_url": url, "license": "CC BY-SA 4.0",
            "classes": [{"class": c["class"], "rounds_run": c.get("rounds_run"),
                         "last_round_date": c.get("last_round_date"),
                         "drivers": [{"position": r["position"], "number": r["number"], "team": r["team"],
                                      "points": r["points"],
                                      "drivers": [{"id": slug(n), "name": n} for n in r["names"]]}
                                     for r in c["drivers"]],
                         "teams": c.get("teams") or []} for c in classes]}


class WikipediaAdapter(Adapter):
    # 4: car numbers and teams from every entry list and from the table itself, one row
    #    per car, crews that raced for two teams, no penalty column read as a race,
    #    Supercars co-drivers in their car
    # 3: class names ("for LMGT3" -> "LMGT3"); 2: positions with footnote marks ("1*")
    version = 4
    def __init__(self, cfg: WikiSeries):
        self.cfg = cfg
        self.info = SeriesInfo(
            id=cfg.id, name=cfg.name, vehicle=cfg.vehicle,
            source="Wikipedia (CC BY-SA 4.0) season articles",
            capabilities=Capabilities(results=True, grid=False, laps=False, classes=cfg.multiclass),
            spec_series=cfg.spec, first_season=cfg.first_season,
        )
        self._cache: dict[int, tuple[list[Event], dict]] = {}

    def _titles(self, season: int) -> list[str]:
        p = season - 1 if self.cfg.straddles else season
        s = f"{(p + 1) % 100:02d}"
        return [t.format(y=season, p=p, s=s) for t in self.cfg.titles]

    def _load(self, season: int):
        if season in self._cache:
            return self._cache[season]
        current = season >= dt.date.today().year
        page = None
        for title in self._titles(season):
            page = _page_html(title, season, current)
            if page:
                break
        if not page:
            raise FetchError(f"no Wikipedia article for {self.cfg.id} {season}")
        title, html = page
        events, sessions = self._parse(season, html)
        self._cache[season] = (events, {"title": title, "sessions": sessions})
        return self._cache[season]

    # --- parsing ---------------------------------------------------------
    def _parse(self, season: int, html: str):
        tabs = tables_with_context(html)
        entries = self._entries(tabs)
        calendar = self._calendar(tabs, season)
        matrices = [(p, t) for p, t in tabs if _is_driver_matrix(t)
                    and not any(w in " ".join(p).lower() for w in ("team", "manufacturer", "teams'"))]
        if not matrices:
            raise FetchError("no drivers' standings table")
        if not self.cfg.multiclass:
            matrices = matrices[:1]
        else:
            # Where an overall table exists (GT World Challenge), the class cups below it
            # list the same cars again: the overall table is the championship.
            # (Unless the article only prints the overall top ten: then the cups say more.)
            overall = [(p, t) for p, t in matrices if _class_name(p, 0).lower() == "overall"]
            if overall and len(overall[0][1]) >= max(len(t) for _, t in matrices):
                matrices = overall[:1]

        races: dict[tuple[int, str], dict] = {}     # (round, session_id) -> {"meta":..., "rows": [...]}
        round_names: dict[int, tuple[str, str | None]] = {}
        official: dict[str | None, list[dict]] = {}
        sessions_per_round: dict[int, int] = {}

        def scan(t):
            """The columns of one standings table: which hold races (and of which round),
            which the car number, team and points."""
            nh = _header_rows(t)
            top = t[0]
            sub = t[1] if nh >= 2 else None
            # Some articles group rounds under a first header row ("Sprint Cup",
            # "Endurance Cup"): then the rounds are in the last header row.
            # (A round spanning both rows says nothing: GT World Challenge's "BRH" sits beside
            # Spa's 6, 12 and 24 h columns.)
            if nh >= 2 and any(t[nh - 1][c] is t[nh - 1][c + 1] and t[nh - 1][c] is not t[0][c]
                               for c in range(2, len(t[nh - 1]) - 1)) \
                    and not all(re.fullmatch(r"(R|Race\s*)?\d+|[SF]R", t[nh - 1][c].text.strip(), re.I) or not t[nh - 1][c].text.strip()
                                for c in range(2, len(t[nh - 1]))):
                top, sub = t[nh - 1], None
            # columns between "Driver" and the points column are races
            cols = []
            seen_round_cells: list[int] = []
            names: dict[int, tuple[str, str | None]] = {}
            num_col = team_col = pts_col = None
            for c in range(2, len(top)):
                label = top[c].text.strip()
                low = label.lower()
                if low.startswith(("points", "pts")):
                    pts_col = c
                    break
                if low in _NUMBER_COLS:
                    num_col = c if num_col is None else num_col
                    continue
                if low.startswith(("team", "entrant")):
                    team_col = c if team_col is None else team_col
                    continue
                if (low in _DETAIL_COLS and not label.isupper()) or label.rstrip(".") in _NOT_A_RACE:
                    continue
                if not label:
                    # An empty divider between groups of rounds. (A note or a second header
                    # can span it, so a stray text in the column is no result.)
                    drivers = [r for r in t[nh:] if c < len(r) and r[0].text.strip().isdigit()]
                    if sum(1 for r in drivers if r[c].text.strip()) <= 0.05 * len(drivers):
                        continue
                rid = id(top[c])
                if rid not in seen_round_cells:
                    seen_round_cells.append(rid)
                rnd = seen_round_cells.index(rid) + 1
                race_label = sub[c].text.strip() if sub is not None and c < len(sub) and sub[c] is not top[c] else ""
                race_label = re.sub(r"\[.*?\]", "", race_label).strip()
                # Several unlabelled races in one round (BTCC, DTM): number them.
                k = sum(1 for _, r, _ in cols if r == rnd) + 1
                if not race_label and any(r == rnd for _, r, _ in cols) or not race_label and c + 1 < len(top) and top[c + 1] is top[c]:
                    race_label = f"R{k}"
                cols.append((c, rnd, race_label))
                link_title = next((tt for h, tt in top[c].links if "/wiki/" in h and not h.startswith("/wiki/File:")
                                   and tt and not tt[0].isdigit() is False), None)
                names.setdefault(rnd, (label.split()[0] if label else f"R{rnd}", link_title))
            # An endurance race scored at 6 h, 12 h and the finish has a column for each:
            # only the finish is a race result.
            hours = lambda lab: re.fullmatch(r"(\d+)\s*h(?:ou)?rs?", lab.strip(), re.I)   # noqa: E731
            for rnd in {r for _, r, _ in cols}:
                labs = [(c, lab) for c, r, lab in cols if r == rnd]
                if len(labs) > 1 and all(hours(lab) for _, lab in labs):
                    keep = max(labs, key=lambda cl: int(hours(cl[1]).group(1)))[0]
                    cols = [(c, r, "" if c == keep else lab) for c, r, lab in cols if r != rnd or c == keep]
            # A round is known by its header and which visit to that circuit it is, so that
            # classes that skip a round (IMSA's prototypes at the GT-only races) still line up.
            keys, count = {}, {}
            for rnd in sorted(names):
                abbr = names[rnd][0].upper()
                count[abbr] = count.get(abbr, 0) + 1
                keys[rnd] = (abbr, count[abbr])
            return nh, cols, names, keys, num_col, team_col, pts_col

        scans = [scan(t) for _, t in matrices]
        order: list[tuple[str, int]] = []           # every round of the season, in running order
        for _, _, _, keys, *_ in scans:
            at = -1
            for rnd in sorted(keys):
                if keys[rnd] in order:
                    at = order.index(keys[rnd])
                else:
                    at += 1
                    order.insert(at, keys[rnd])

        for ci, (path, t) in enumerate(matrices):
            cls = _class_name(path, ci) if self.cfg.multiclass else None
            if cls in official:
                # Sub-tables under one heading (GT World Challenge's Gold / Silver / Bronze
                # cups) repeat cars already in the first table.
                continue
            official[cls] = []
            nh, cols, names, keys, num_col, team_col, pts_col = scans[ci]
            season_round = {rnd: order.index(k) + 1 for rnd, k in keys.items()}
            cols = [(c, season_round[rnd], lab) for c, rnd, lab in cols]
            for rnd, name in names.items():
                round_names.setdefault(season_round[rnd], name)
            per_round = {}
            for _, rnd, lab in cols:
                per_round.setdefault(rnd, []).append(lab)
            for rnd, labs in per_round.items():
                sessions_per_round.setdefault(rnd, len(labs))
            # data rows, grouping crews that share a position cell (rowspan)
            groups: list[list[list[Cell]]] = []
            for row in t[nh:]:
                if len(row) < 3 or not row[0].text.strip() or row[0].header and not row[0].text.strip().isdigit():
                    if row and row[0].text.lower().startswith(("pos", "source")):
                        continue
                if len(row) < 3:
                    continue
                if groups and row[0] is groups[-1][0][0] and self.cfg.multiclass:
                    groups[-1].append(row)
                else:
                    groups.append([row])
            for g in groups:
                if len(g[0]) > 3 and g[0][1] is g[0][3]:
                    continue                # a note spanning the table ("Guest drivers ...")
                names = []
                for row in g:
                    for n in (row[1].lines or [row[1].text]):
                        n = _clean_name(n)
                        if n and n not in names:        # a crew listed once per team it drove for
                            names.append(n)
                if not names or names[0].lower().startswith(("pos", "driver", "rider")):
                    continue
                first = g[0]

                def cell(row, c):
                    return row[c].text.strip() if c is not None and c < len(row) else ""
                number = next((n for n in (_car_number(cell(r, num_col)) for r in g) if n), None)
                team = next((x for x in (re.sub(r"\[.*?\]", "", cell(r, team_col)).strip() for r in g) if x), None)
                pts = _points(cell(first, pts_col)) if pts_col is not None else None
                pos = re.sub(r"\D", "", first[0].text)
                official[cls].append({"position": int(pos) if pos else None, "names": names,
                                      "number": number, "team": team, "points": pts})
                for c, rnd, lab in cols:
                    # A crew that raced for two teams has a row for each: the result is
                    # in whichever row has one for this race.
                    hit = next(((row, r) for row in g if c < len(row)
                                for r in [_cell_result(row[c])] if r is not None), None)
                    if hit is None:
                        continue
                    row, res = hit
                    row_team = re.sub(r"\[.*?\]", "", cell(row, team_col)).strip() or team
                    labels = per_round[rnd]
                    sess_id, typ = self._session_for(lab, labels)
                    key = (rnd, sess_id)
                    races.setdefault(key, {"type": typ, "label": lab, "rows": []})
                    races[key]["rows"].append((cls, names, res, row_team, _car_number(cell(row, num_col)) or number))

        # A calendar with a row per race (Super Formula, Formula E, Asian Le Mans) where the
        # standings group races by meeting: hand the rows out in date order, a meeting
        # taking as many as it has races, and date it by its last race.
        if len(calendar) != len(sessions_per_round) and len(calendar) == sum(sessions_per_round.values()):
            rows = sorted(calendar.values(), key=lambda r: r.get("date") or "9999")
            calendar, k = {}, 0
            for rnd in sorted(sessions_per_round):
                n = sessions_per_round[rnd]
                calendar[rnd] = rows[k + n - 1]
                k += n

        events: list[Event] = []
        for rnd in sorted(round_names):
            abbr, link_title = round_names[rnd]
            cal = calendar.get(rnd, {})
            sess = [SessionRef(sid, races[(rnd, sid)]["type"], races[(rnd, sid)]["label"] or "Race")
                    for (r, sid) in sorted(races) if r == rnd]
            if not sess:
                continue
            name = link_title or cal.get("circuit") or abbr
            name = re.sub(rf"^{season}\s+|^{season - 1}[–-]\d+\s+", "", name)
            date = cal.get("date") or ""
            if date and dt.date.fromisoformat(date) >= dt.date.today():
                continue
            events.append(Event(
                id=f"{rnd:02d}-{slug(abbr)}", round=rnd, name=name, date=date,
                circuit=Circuit(id=slug(cal.get("circuit") or abbr), name=cal.get("circuit") or abbr,
                                locality=cal.get("locality")),
                sessions=sess,
            ))
        # last_round_date lets a reader tell when the table is behind the results it
        # holds (a feed publishes Sunday's race before the article is updated).
        def run(cls):
            return {rnd for (rnd, _), race in races.items() if any(row[0] == cls for row in race["rows"])}
        standings = [{"class": cls, "drivers": [r for r in rows if r["points"] is not None],
                      "teams": [] if self.cfg.multiclass else team_standings(tabs),
                      "rounds_run": len(run(cls)),
                      "last_round_date": max((calendar.get(r, {}).get("date") or "" for r in run(cls)),
                                             default="") or None}
                     for cls, rows in official.items()]
        # Entry lists number rounds by meeting, or by race where the calendar does
        # (BTCC's "rounds 1-30"): turn race numbers into meetings.
        listed = [r for v in entries.values() for e in v if e["rounds"] for r in e["rounds"]]
        n_races = sum(sessions_per_round.values())
        if listed and len(sessions_per_round) < max(listed) <= n_races:
            meeting, k = {}, 0
            for rnd in sorted(sessions_per_round):
                for _ in range(sessions_per_round[rnd]):
                    k += 1
                    meeting[k] = rnd
            for v in entries.values():
                for e in v:
                    if e["rounds"]:
                        e["rounds"] = {meeting[r] for r in e["rounds"] if r in meeting}
        elif listed and max(listed) > n_races:
            for v in entries.values():
                for e in v:
                    e["rounds"] = None
        return events, {"races": races, "entries": entries,
                        "round_series": {r: c.get("series", "") for r, c in calendar.items()},
                        "standings": [c for c in standings if c["drivers"]]}

    def _session_for(self, label: str, labels_in_round: list[str]) -> tuple[str, SessionType]:
        key = label.upper()
        if key in self.cfg.labels:
            return self.cfg.labels[key]
        if len(set(labels_in_round)) <= 1:
            return "race", SessionType.RACE
        idx = labels_in_round.index(label) + 1
        return f"race{idx}", SessionType.RACE

    def _entries(self, tabs) -> dict[str, list[dict]]:
        """driver name -> the cars they were entered in: [{team, number, rounds, scope}],
        from the entry lists (one per class, or per cup, in some series). rounds is the
        set of round numbers the list gives, None for the whole season."""
        out: dict[str, list[dict]] = {}
        for path, t in tabs:
            p = " ".join(path).lower()
            if not t or _is_driver_matrix(t) or any(w in p for w in ("championship", "standings", "results")) \
                    or not any(w in p for w in ("entr", "teams and drivers", "drivers", "riders")):
                continue
            # The column names can sit under a title row ("Full season entries").
            for hi in range(min(3, len(t))):
                head = [c.text.lower() for c in t[hi]]
                ti = next((i for i, h in enumerate(head) if h.startswith(("team", "entrant"))), None)
                di = next((i for i, h in enumerate(head) if h.startswith(("driver", "rider"))), None)
                if ti is not None and di is not None:
                    break
            else:
                continue
            ni = next((i for i, h in enumerate(head) if h in _NUMBER_COLS), None)
            ri = next((i for i, h in enumerate(head) if i > di and h.startswith("round")), None)
            for row in t[hi + 1:]:
                if len(row) <= max(ti, di):
                    continue
                team = re.sub(r"\[.*?\]", "", row[ti].text).strip() or None
                num = _car_number(row[ni].text) if ni is not None and ni < len(row) else None
                rounds = _rounds(row[ri].text) if ri is not None and ri < len(row) else None
                for name in (row[di].lines or [row[di].text]):
                    name = _clean_name(name)
                    if name:
                        out.setdefault(name, []).append({"team": team, "number": num, "rounds": rounds,
                                                         "scope": path[-1].lower() if path else ""})
        return out

    def _calendar(self, tabs, season: int) -> dict[int, dict]:
        out: dict[int, dict] = {}
        for path, t in tabs:
            p = " ".join(path).lower()
            if not t or not any(w in p for w in ("calendar", "schedule")):
                continue
            head = [c.text.lower() for c in t[0]]
            if not head or not head[0].startswith(("round", "rnd", "no")):
                continue
            ci = next((i for i, h in enumerate(head) if h.startswith(("circuit", "track", "venue"))), 1)
            si = next((i for i, h in enumerate(head) if h.startswith("series")), None)
            for row in t[1:]:
                if not row or not row[0].text.strip().isdigit():
                    continue
                rnd = int(row[0].text.strip())
                circuit_text = row[ci].text if ci < len(row) else ""
                circuit, _, locality = circuit_text.partition(",")
                date = None
                # usually after the circuit; some calendars (MotoGP) put the date first
                for cells in (row[ci + 1:], row[1:ci]):
                    for c in cells:
                        d = _parse_date(c.text, season)
                        if d:
                            date = d
                    if date:
                        break
                # A winter series' season starts in the autumn of the year before; its
                # summer finale (Formula E races into July and August) is in the season's year.
                if self.cfg.straddles and date and int(date[5:7]) >= 9:
                    date = f"{season - 1}{date[4:]}"
                out[rnd] = {"circuit": circuit.strip(), "locality": locality.strip() or None, "date": date,
                            "series": row[si].text.strip() if si is not None and si < len(row) else ""}
            if out:
                break
        return out

    @staticmethod
    def _pair_codrivers(results: list[Result], races: dict) -> list[Result]:
        """Supercars' endurance rounds: the co-driver has a row of their own, under their
        own number, with the car's finishing position. Two rows on one position are one car
        if it is a race of shared cars, or one driver has only a handful of races all season."""
        starts: dict[str, int] = {}
        for race in races.values():
            for row in race["rows"]:
                for n in row[1]:
                    starts[n] = starts.get(n, 0) + 1
        by_pos: dict[int, list[Result]] = {}
        for r in results:
            if r.position is not None:
                by_pos.setdefault(r.position, []).append(r)
        drop = set()
        # Cars are shared in a race where many cars have two drivers; there, a regular of
        # another team or half of the season can be the second driver too.
        shared = sum(len(p) == 2 for p in by_pos.values()) + sum(len(r.competitors) > 1 for r in results) >= 5
        for pair in by_pos.values():
            if len(pair) != 2:
                continue
            a, b = sorted(pair, key=lambda r: -starts.get(r.competitors[0].name, 0))
            if shared or a.team == b.team or starts.get(b.competitors[0].name, 0) <= 4 < starts.get(a.competitors[0].name, 0):
                a.competitors.extend(c for c in b.competitors if c.id not in {x.id for x in a.competitors})
                drop.add(id(b))
        return [r for r in results if id(r) not in drop]

    # --- adapter API -----------------------------------------------------
    def standings(self, season: int) -> dict | None:
        """The championship tables as the article prints them: official points, so
        bonus points, dropped scores and penalties are all in."""
        events, meta = self._load(season)
        classes = meta["sessions"]["standings"]
        if not classes:
            return None
        # Tables without a number or team column: take them from the entry list.
        entries, last = meta["sessions"]["entries"], max((e.round for e in events), default=1)
        for c in classes:
            for r in c["drivers"]:
                if not r["number"] or not r["team"]:
                    e = pick_entry(entries, r["names"], last)
                    r["number"], r["team"] = r["number"] or e["number"], r["team"] or e["team"]
        title = meta["title"]
        return standings_json(classes, f"https://en.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}")

    def calendar(self, season: int) -> list[Event]:
        events, _ = self._load(season)
        return events

    def session(self, season: int, event: Event, ref: SessionRef) -> SessionData:
        _, meta = self._load(season)
        race = meta["sessions"]["races"][(event.round, ref.id)]
        entries = meta["sessions"]["entries"]
        results = []
        cars: dict[tuple, Result] = {}
        cup = meta["sessions"].get("round_series", {}).get(event.round, "")
        team_of = {e["number"]: e["team"] for v in entries.values() for e in v if e["number"] and e["team"]}
        for cls, names, (pos, status, pole), team, num in race["rows"]:
            listed = pick_entry(entries, names, event.round, cup)
            num = num or listed["number"]
            team = team or listed["team"] or team_of.get(num)
            # Tables that give each driver of a car a row of their own (WEC): one car, one result.
            key = (cls, num, pos, status)
            if num and key in cars:
                crew = cars[key].competitors
                crew.extend(Competitor(slug(n), n) for n in names if slug(n) not in {c.id for c in crew})
                continue
            res = Result(
                position=pos, number=num or slug(names[0]),
                competitors=[Competitor(slug(n), n) for n in names],
                team=team, status=status, car_class=cls,
                grid=1 if pole and not self.cfg.multiclass else None,
            )
            results.append(res)
            if num:
                cars[key] = res
        if self.cfg.codrivers:
            results = self._pair_codrivers(results, meta["sessions"]["races"])
        results.sort(key=lambda r: (r.car_class or "", r.position is None, r.position or 0))
        title = meta["title"]
        return SessionData(
            series=self.cfg.id, season=season, event_id=event.id, session=ref, results=results,
            source_urls=[f"https://en.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}"],
            notes=["From the season article's drivers' standings table (CC BY-SA 4.0). "
                   "No grid, lap times or retirement causes; grid=1 marks the pole sitter only."],
        )
