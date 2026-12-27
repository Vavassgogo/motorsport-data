"""Al Kamel Systems timing sites in their classic, public form
(e.g. imsa.results.alkamelcloud.com).

The site is a normal public page: a GET form takes `season` and `evvent`, and the
page lists direct links to every session's files. We read three CSVs per race:
    03_Results_Race_*.CSV     classification (overall position, class, crew)
    02_Grid_Race_*.CSV        starting grid
    23_Time Cards_Race*.CSV   every lap: 3 sectors, driver, pit, flag
Long races are split into hourly folders; the last hour holds the complete files.

The newer single-page Al Kamel apps (e.g. fiawec.alkamelsystems.com) use a private
back end and are deliberately not touched.
"""
from __future__ import annotations

import csv
import datetime as dt
import html as htmlmod
import io
import re
import urllib.parse
from dataclasses import dataclass

from ..http import FetchError, fetch
from ..schema import (Capabilities, Circuit, Competitor, Event, Lap, Result, SeriesInfo, SessionData,
                      SessionRef, SessionType, Status)
from ..util import parse_clock, slug
from .base import Adapter


@dataclass
class AlkamelSeries:
    id: str
    name: str
    host: str
    championship: str          # regex matched against the championship folder name
    first_season: int = 2022
    multiclass: bool = True    # False: CLASS holds a rookie/cup marker, not a separate race


SERIES = [
    AlkamelSeries("imsa", "IMSA WeatherTech SportsCar Championship", "imsa.results.alkamelcloud.com",
                  r"IMSA WeatherTech"),
    AlkamelSeries("imsa-mpc", "IMSA Michelin Pilot Challenge", "imsa.results.alkamelcloud.com",
                  r"Michelin Pilot Challenge"),
    AlkamelSeries("elms", "European Le Mans Series", "elms.alkamelsystems.com", r"^\d+_European Le Mans Series$"),
    AlkamelSeries("f4-spain", "F4 Spanish Championship", "f4spain-e3.alkamelsystems.com", r"F4\s*Spain",
                  first_season=2024, multiclass=False),
    AlkamelSeries("eurocup-3", "Eurocup-3", "f4spain-e3.alkamelsystems.com", r"Eurocup\s*-?3",
                  first_season=2024, multiclass=False),
    # WEC and Asian Le Mans moved to the new Al Kamel app (private back end, not used).
    # These classic hosts answered 503 in Nov 2026; tried each run, Wikipedia used otherwise.
    AlkamelSeries("wec", "FIA World Endurance Championship", "fiawec.results.alkamelcloud.com", r"FIA WEC|WEC"),
    AlkamelSeries("alms", "Asian Le Mans Series", "alms.results.alkamelcloud.com", r"Asian Le Mans|ALMS"),
]

_STATUS = {"classified": Status.FINISHED, "retired": Status.DNF_OTHER, "not classified": Status.DNF_OTHER,
           "dnf": Status.DNF_OTHER, "dsq": Status.DSQ, "disqualified": Status.DSQ, "excluded": Status.DSQ,
           "dns": Status.DNS, "did not start": Status.DNS}
_RESULT_PRIORITY = ("_official", "_provisional", "_unofficial", "")  # unsuffixed ranks last
_RACE_FOLDER = re.compile(r"^(\d{12})_(Race(?:\s*\d+)?)$", re.I)
_HOUR = re.compile(r"/(?:\d+_)?Hour (\d+)/")


def _tidy_name(name: str) -> str:
    """'Griffin PEEBLES' -> 'Griffin Peebles' (timing sheets capitalise surnames)."""
    return " ".join(w.capitalize() if w.isupper() and len(w) > 1 else w for w in name.split())


def _csv(raw: bytes) -> list[dict[str, str]]:
    text = raw.decode("utf-8-sig", errors="replace")
    rows = list(csv.reader(io.StringIO(text), delimiter=";"))
    if not rows:
        return []
    head = [h.strip() for h in rows[0]]
    return [{head[i]: v.strip() for i, v in enumerate(r) if i < len(head)} for r in rows[1:] if any(r)]


def classification_from_analysis(laps: list[dict[str, str]]) -> list[dict[str, str]]:
    """Results rows (as in the classification CSV) rebuilt from the lap analysis CSV."""
    last: dict[str, dict[str, str]] = {}
    for r in laps:
        if r.get("LAP_NUMBER", "").isdigit() and (r["NUMBER"] not in last or
                                                  int(r["LAP_NUMBER"]) > int(last[r["NUMBER"]]["LAP_NUMBER"])):
            last[r["NUMBER"]] = r
    order = sorted(last.values(), key=lambda r: (-int(r["LAP_NUMBER"]), parse_clock(r.get("ELAPSED")) or 1e9))
    out = []
    for pos, r in enumerate(order, start=1):
        first, _, second = (r.get("DRIVER_NAME") or "").partition(" ")
        out.append({"POSITION": str(pos), "NUMBER": r["NUMBER"], "STATUS": "Classified",
                    "LAPS": r["LAP_NUMBER"], "TOTAL_TIME": r.get("ELAPSED", ""), "GAP_FIRST": "",
                    "TEAM": r.get("TEAM", ""), "CLASS": r.get("CLASS", ""), "VEHICLE": r.get("MANUFACTURER", ""),
                    "DRIVER_FIRSTNAME": first, "DRIVER_SECONDNAME": second})
    return out


class AlkamelAdapter(Adapter):
    version = 2   # v2: retirements detected from the time cards; lap elapsed time

    def __init__(self, cfg: AlkamelSeries):
        self.cfg = cfg
        if not cfg.multiclass:
            self.version = 3   # v3: single-seater driver names; the rookie flag is no longer a class
        self.base = f"https://{cfg.host}/"
        self.info = SeriesInfo(
            id=cfg.id, name=cfg.name, vehicle="car",
            source=f"Al Kamel Systems timing ({cfg.host})",
            capabilities=Capabilities(results=True, grid=True, laps=True, sectors=True, classes=cfg.multiclass),
            first_season=cfg.first_season,
        )
        self._events: dict[int, list[tuple[Event, dict]]] = {}

    def _season_value(self, season: int) -> str:
        """Option values differ per site ('25_2025' on IMSA, '20_2025' on ELMS): read them."""
        if not hasattr(self, "_seasons"):
            root = fetch(self.base, cache=False).decode("utf-8", "replace")
            m = re.search(r'<select name="season"[^>]*>(.*?)</select>', root, re.S)
            vals = re.findall(r'<option Value="([^"]+)"', m.group(1), re.I) if m else []
            self._seasons = {int(v.split("_")[-1]): v for v in vals if v.split("_")[-1].isdigit()}
        if season not in self._seasons:
            raise FetchError(f"{self.cfg.host}: no season {season}")
        return self._seasons[season]

    def _page(self, season: int, event: str | None, current: bool) -> str:
        q = {"season": self._season_value(season)}
        if event:
            q["evvent"] = event
        return fetch(self.base + "?" + urllib.parse.urlencode(q), cache=not current).decode("utf-8", "replace")

    def calendar(self, season: int) -> list[Event]:
        current = season >= dt.date.today().year
        page = self._page(season, None, current)
        m = re.search(r'<select name="evvent"[^>]*>(.*?)</select>', page, re.S)
        if not m:
            raise FetchError(f"{self.cfg.host}: no event selector")
        options = [htmlmod.unescape(v) for v in re.findall(r'<option Value="([^"]+)"', m.group(1), re.I)]
        out: list[tuple[Event, dict]] = []
        today = dt.date.today()
        for opt in options:
            links = [urllib.parse.unquote(htmlmod.unescape(x))
                     for x in re.findall(r'href="(Results/[^"]+)"', self._page(season, opt, current))]
            races: dict[str, list[str]] = {}
            for link in links:
                parts = link.split("/")
                if len(parts) < 5 or not re.search(self.cfg.championship, parts[3]):
                    continue
                fm = _RACE_FOLDER.match(parts[4])
                if fm:
                    races.setdefault(parts[4], []).append(link)
            if not races:
                continue
            sessions, files = [], {}
            ordered = sorted(races)
            for i, folder in enumerate(ordered, start=1):
                stamp, label = _RACE_FOLDER.match(folder).groups()
                sid = "race" if len(ordered) == 1 else f"race{i}"
                start = dt.datetime.strptime(stamp, "%Y%m%d%H%M")
                sessions.append(SessionRef(sid, SessionType.RACE, label, start.isoformat()))
                files[sid] = races[folder]
            race_day = dt.datetime.strptime(_RACE_FOLDER.match(ordered[-1]).group(1), "%Y%m%d%H%M").date()
            if race_day >= today:
                continue
            name = re.sub(r"^\d+_", "", opt)
            out.append((Event(id="", round=0, name=name, date=race_day.isoformat(),
                              circuit=Circuit(id=slug(re.sub(r"\s*\(.*?\)", "", name)), name=name),
                              sessions=sessions), files))
        out.sort(key=lambda x: x[0].date)
        for rnd, (ev, _) in enumerate(out, start=1):
            ev.round = rnd
            ev.id = f"{rnd:02d}-{ev.circuit.id}"
        self._events[season] = out
        return [ev for ev, _ in out]

    def _pick(self, files: list[str], kind: str) -> str | None:
        """Best file of a kind: prefer official > provisional > unofficial, then the last hour folder."""
        cands = [f for f in files if f.lower().endswith(".csv") and kind in f.split("/")[-1].lower()]
        if not cands:
            return None

        def score(f: str):
            # Latest hour folder first (it holds the complete race), then the most official version.
            name = f.split("/")[-1].lower().rsplit(".", 1)[0]
            pri = next((i for i, p in enumerate(_RESULT_PRIORITY[:-1]) if name.endswith(p)), len(_RESULT_PRIORITY))
            hour = _HOUR.search(f)
            return (-(int(hour.group(1)) if hour else 10_000), pri)
        return sorted(cands, key=score)[0]

    def session(self, season: int, event: Event, ref: SessionRef) -> SessionData:
        if season not in self._events:
            self.calendar(season)
        files = next(f for ev, f in self._events[season] if ev.id == event.id)[ref.id]
        res_file = self._pick(files, "03_results_") or self._pick(files, "03_classification_")
        url = lambda f: self.base + urllib.parse.quote(f)
        if res_file:
            rows = _csv(fetch(url(res_file)))
        else:
            # Some races publish the classification as a PDF only, but the lap-by-lap CSV is
            # there: laps completed, then race time, give the finishing order.
            an = self._pick(files, "23_analysis_")
            if not an:
                raise FetchError("no results CSV")
            res_file = an
            rows = classification_from_analysis(_csv(fetch(url(an))))
        grid_rows = []
        grid_file = self._pick(files, "02_grid_")
        if grid_file:
            try:
                grid_rows = _csv(fetch(url(grid_file)))
            except FetchError:
                pass
        overall_grid = {r.get("NUMBER"): int(r["POSITION"]) for r in grid_rows if r.get("POSITION", "").isdigit()}

        # ---- laps first: they say who was still running at the end ----
        laps: list[Lap] = []
        tc = self._pick(files, "23_time cards") or self._pick(files, "23_analysis_")
        urls = [url(res_file)]
        if tc:
            try:
                for r in _csv(fetch(url(tc))):
                    if not r.get("LAP_NUMBER", "").isdigit():
                        continue
                    secs = [parse_clock(r.get(k)) for k in ("S1", "S2", "S3")]
                    laps.append(Lap(
                        number=r["NUMBER"], lap=int(r["LAP_NUMBER"]), time_s=parse_clock(r.get("LAP_TIME")),
                        sectors=secs if any(s is not None for s in secs) else None,
                        pit=bool(r.get("CROSSING_FINISH_LINE_IN_PIT")),
                        elapsed_s=parse_clock(r.get("ELAPSED")),
                        driver=_tidy_name(r["DRIVER_NAME"]) if r.get("DRIVER_NAME") else None,
                        flag=r.get("FLAG_AT_FL") or None,
                    ))
                urls.append(url(tc))
            except FetchError:
                pass
        last_cross: dict[str, float] = {}
        for lp in laps:
            if lp.elapsed_s is not None:
                last_cross[lp.number] = max(last_cross.get(lp.number, 0.0), lp.elapsed_s)

        ordered = sorted(rows, key=lambda r: int(r["POSITION"]) if r.get("POSITION", "").isdigit() else 9999)
        # The chequered flag falls when the overall leader completes the race; every
        # car that crosses the line after that took the flag. A car whose last crossing
        # is earlier had stopped, even if the timing sheet calls it "Classified"
        # (IMSA classifies every car; WEC/ELMS classify retirees past 70% distance).
        leader = next((r["NUMBER"] for r in ordered if r.get("POSITION") == "1"), None)
        flag_time = last_cross.get(leader) if leader else None

        results: list[Result] = []
        class_pos: dict[str, int] = {}
        for r in ordered:
            cls = (r.get("CLASS") or "").strip() or None
            if not self.cfg.multiclass:
                cls = None
            st = _STATUS.get(r.get("STATUS", "").lower(), Status.DNF_OTHER)
            detail = r.get("STATUS") or None
            if st == Status.FINISHED and flag_time is not None and r["NUMBER"] in last_cross \
                    and last_cross[r["NUMBER"]] < flag_time - 1.0:
                st, detail = Status.DNF_OTHER, f"{detail} (not running at the finish)"
            pos = None
            if st == Status.FINISHED and r.get("POSITION", "").isdigit():
                class_pos[cls] = class_pos.get(cls, 0) + 1
                pos = class_pos[cls]
            crew = []
            for k in range(1, 7):
                first, last = r.get(f"DRIVER{k}_FIRSTNAME", ""), r.get(f"DRIVER{k}_SECONDNAME", "")
                full = f"{first} {last}".strip() or r.get(f"DRIVER_{k}", "")
                if not full and k == 1:   # single-seater sheets: DRIVER_FIRSTNAME, no index
                    full = f"{r.get('DRIVER_FIRSTNAME', '')} {r.get('DRIVER_SECONDNAME', '')}".strip()
                if full:
                    full = _tidy_name(full)
                    crew.append(Competitor(slug(full), full, r.get(f"DRIVER{k}_COUNTRY") or r.get("DRIVER_COUNTRY") or None))
            gap = r.get("GAP_FIRST", "")
            results.append(Result(
                position=pos, number=r["NUMBER"], competitors=crew, team=r.get("TEAM") or None,
                constructor=r.get("VEHICLE") or None, car_class=cls, status=st,
                status_detail=detail,
                laps=int(r["LAPS"]) if r.get("LAPS", "").isdigit() else None,
                time_s=parse_clock(r.get("TOTAL_TIME")),
                gap_laps=int(gap.split()[0]) if gap.endswith(("Lap", "Laps")) else None,
                gap_s=parse_clock(gap) if gap and not gap.endswith(("Lap", "Laps")) and gap != "-" else None,
            ))
        # grid position inside the class, from the overall grid order
        by_class: dict[str | None, list[Result]] = {}
        for res in sorted((x for x in results if x.number in overall_grid), key=lambda x: overall_grid[x.number]):
            by_class.setdefault(res.car_class, []).append(res)
        for lst in by_class.values():
            for i, res in enumerate(lst, start=1):
                res.grid = i

        return SessionData(series=self.cfg.id, season=season, event_id=event.id, session=ref,
                           results=results, laps=laps, sector_count=3 if laps else None, source_urls=urls,
                           notes=["Positions and grid are within each class. Retirement causes are not published."])


class FallbackAdapter(Adapter):
    """Use the primary source when it answers, otherwise the fallback (per season)."""

    def __init__(self, primary: Adapter, fallback: Adapter):
        self.primary, self.fallback = primary, fallback
        self.info = primary.info
        self.version = primary.version
        self._used: dict[int, Adapter] = {}

    def calendar(self, season: int) -> list[Event]:
        try:
            events = self.primary.calendar(season)
            self._used[season] = self.primary
            return events
        except Exception as e:  # noqa: BLE001
            print(f"[{self.info.id} {season}] primary source unavailable ({e}); using fallback")
            self._used[season] = self.fallback
            return self.fallback.calendar(season)

    def session(self, season: int, event: Event, ref: SessionRef) -> SessionData:
        if season not in self._used:
            self.calendar(season)
        return self._used[season].session(season, event, ref)

    def standings(self, season: int) -> dict | None:
        for ad in (self.primary, self.fallback):
            try:
                table = ad.standings(season)
            except Exception as e:  # noqa: BLE001 - the other source may still have them
                print(f"[{self.info.id} {season}] standings from {type(ad).__name__} failed: {e}")
                continue
            if table:
                return table
        return None
