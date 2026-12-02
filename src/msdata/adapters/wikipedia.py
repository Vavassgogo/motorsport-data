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
    WikiSeries("alms", "Asian Le Mans Series", ["{p}–{s} Asian Le Mans Series"], multiclass=True, straddles=True),
    WikiSeries("supercars", "Supercars Championship", ["{y} Supercars Championship"]),
    WikiSeries("btcc", "British Touring Car Championship", ["{y} British Touring Car Championship"]),
    WikiSeries("dtm", "DTM", ["{y} Deutsche Tourenwagen Masters", "{y} DTM"]),
    WikiSeries("gtwc-europe", "GT World Challenge Europe", ["{y} GT World Challenge Europe"], multiclass=True),
]

_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september",
     "october", "november", "december"], start=1)}
_DATE = re.compile(r"(\d{1,2})\s*(?:[–-]\s*\d{1,2}\s*)?([A-Z][a-z]+)|([A-Z][a-z]+)\s+(\d{1,2})")
_NON_RESULT = {"", "—", "–", "-"}


def _page_html(title: str, season: int, current: bool) -> tuple[str, str] | None:
    q = urllib.parse.urlencode({"action": "parse", "page": title, "redirects": 1, "prop": "text",
                                "format": "json", "formatversion": 2})
    try:
        d = json.loads(fetch(f"{API}?{q}", cache=not current))
    except FetchError:
        return None
    if "error" in d:
        return None
    return d["parse"]["title"], d["parse"]["text"]


def _parse_date(text: str, year: int) -> str | None:
    m = None
    for m in _DATE.finditer(text):
        pass                                   # last date in the cell is the race day
    if not m:
        return None
    day, month = (m.group(1), m.group(2)) if m.group(1) else (m.group(4), m.group(3))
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
    return a.startswith("pos") and b.startswith("driver")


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


class WikipediaAdapter(Adapter):
    version = 3   # 3: class names ("for LMGT3" -> "LMGT3"); 2: positions with footnote marks ("1*")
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

        races: dict[tuple[int, str], dict] = {}     # (round, session_id) -> {"meta":..., "rows": [...]}
        round_names: dict[int, tuple[str, str | None]] = {}
        for ci, (path, t) in enumerate(matrices):
            cls = _class_name(path, ci) if self.cfg.multiclass else None
            nh = _header_rows(t)
            top = t[0]
            sub = t[1] if nh >= 2 else None
            # Some articles group rounds under a first header row ("Sprint Cup",
            # "Endurance Cup"): then the rounds are in the last header row.
            if nh >= 2 and any(t[nh - 1][c] is t[nh - 1][c + 1] for c in range(2, len(t[nh - 1]) - 1)) \
                    and not all(re.fullmatch(r"(R|Race\s*)?\d+|[SF]R", t[nh - 1][c].text.strip(), re.I) or not t[nh - 1][c].text.strip()
                                for c in range(2, len(t[nh - 1]))):
                top, sub = t[nh - 1], None
            # columns between "Driver" and the points column are races
            cols = []
            seen_round_cells: list[int] = []
            for c in range(2, len(top)):
                label = top[c].text.strip()
                if label.lower().startswith(("points", "pts")):
                    break
                if label.lower() in ("no.", "no", "car", "team", "#"):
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
                round_names.setdefault(rnd, (label.split()[0] if label else f"R{rnd}", link_title))
            per_round = {}
            for _, rnd, lab in cols:
                per_round.setdefault(rnd, []).append(lab)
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
                names = []
                for row in g:
                    names.extend(row[1].lines or [row[1].text])
                names = [re.sub(r"\s*\((?:[A-Z]{1,3}|R|G)\)$", "", re.sub(r"\[.*?\]", "", n)).strip() for n in names if n.strip()]
                if not names or names[0].lower().startswith(("pos", "driver")):
                    continue
                first = g[0]
                for c, rnd, lab in cols:
                    if c >= len(first):
                        continue
                    res = _cell_result(first[c])
                    if res is None:
                        continue
                    labels = per_round[rnd]
                    sess_id, typ = self._session_for(lab, labels)
                    key = (rnd, sess_id)
                    races.setdefault(key, {"type": typ, "label": lab, "rows": []})
                    races[key]["rows"].append((cls, names, res))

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
        return events, {"races": races, "entries": entries}

    def _session_for(self, label: str, labels_in_round: list[str]) -> tuple[str, SessionType]:
        key = label.upper()
        if key in self.cfg.labels:
            return self.cfg.labels[key]
        if len(set(labels_in_round)) <= 1:
            return "race", SessionType.RACE
        idx = labels_in_round.index(label) + 1
        return f"race{idx}", SessionType.RACE

    def _entries(self, tabs) -> dict[str, tuple[str | None, str | None]]:
        """driver name -> (team, car number), from the entry list."""
        out: dict[str, tuple[str | None, str | None]] = {}
        for path, t in tabs:
            if not t or not any(w in " ".join(path).lower() for w in ("entr", "teams and drivers", "drivers")):
                continue
            head = [c.text.lower() for c in t[0]]
            ti = next((i for i, h in enumerate(head) if h.startswith(("team", "entrant"))), None)
            di = next((i for i, h in enumerate(head) if h.startswith("driver")), None)
            ni = next((i for i, h in enumerate(head) if h in ("no.", "no", "car no.", "#", "number")), None)
            if ti is None or di is None:
                continue
            for row in t[1:]:
                if len(row) <= max(ti, di):
                    continue
                team = re.sub(r"\[.*?\]", "", row[ti].text).strip() or None
                num = row[ni].text.strip() if ni is not None and ni < len(row) else None
                for name in (row[di].lines or [row[di].text]):
                    name = re.sub(r"\[.*?\]", "", name).strip()
                    if name and name not in out:
                        out[name] = (team, num if num and num[:3].isdigit() else None)
            if out:
                break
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
            for row in t[1:]:
                if not row or not row[0].text.strip().isdigit():
                    continue
                rnd = int(row[0].text.strip())
                circuit_text = row[ci].text if ci < len(row) else ""
                circuit, _, locality = circuit_text.partition(",")
                date = None
                for c in row[ci + 1:]:
                    year = season
                    d = _parse_date(c.text, year)
                    if d:
                        date = d
                if self.cfg.straddles and date and int(date[5:7]) >= 7:
                    date = f"{season - 1}{date[4:]}"
                out[rnd] = {"circuit": circuit.strip(), "locality": locality.strip() or None, "date": date}
            if out:
                break
        return out

    # --- adapter API -----------------------------------------------------
    def calendar(self, season: int) -> list[Event]:
        events, _ = self._load(season)
        return events

    def session(self, season: int, event: Event, ref: SessionRef) -> SessionData:
        _, meta = self._load(season)
        race = meta["sessions"]["races"][(event.round, ref.id)]
        entries = meta["sessions"]["entries"]
        results = []
        for cls, names, (pos, status, pole) in race["rows"]:
            team, num = entries.get(names[0], (None, None))
            results.append(Result(
                position=pos, number=num or slug(names[0]),
                competitors=[Competitor(slug(n), n) for n in names],
                team=team, status=status, car_class=cls,
                grid=1 if pole and not self.cfg.multiclass else None,
            ))
        results.sort(key=lambda r: (r.car_class or "", r.position is None, r.position or 0))
        title = meta["title"]
        return SessionData(
            series=self.cfg.id, season=season, event_id=event.id, session=ref, results=results,
            source_urls=[f"https://en.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}"],
            notes=["From the season article's drivers' standings table (CC BY-SA 4.0). "
                   "No grid, lap times or retirement causes; grid=1 marks the pole sitter only."],
        )
