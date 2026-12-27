"""Offline tests: no network. Fixtures are real source excerpts saved once."""
import collections
import json
from pathlib import Path

import pytest

from msdata.adapters import f1, motogp, nascar
from msdata.schema import Status, to_json, Result, Competitor
from msdata.util import parse_clock, slug

FIX = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize("text,expected", [
    ("1:42:06.304", 6126.304),
    ("1'53.624", 113.624),
    ("1:22.167", 82.167),
    ("53.624", 53.624),
    ("+5.2", 5.2),
    ("", None),
    (None, None),
    ("DNF", None),
])
def test_parse_clock(text, expected):
    got = parse_clock(text)
    assert got == pytest.approx(expected) if expected is not None else got is None


def test_slug():
    assert slug("São Paulo Grand Prix") == "sao-paulo-grand-prix"


@pytest.mark.parametrize("text,status", [
    ("Finished", Status.FINISHED), ("+1 Lap", Status.FINISHED), ("Engine", Status.DNF_MECHANICAL),
    ("Collision", Status.DNF_ACCIDENT), ("Retired", Status.DNF_OTHER), ("Disqualified", Status.DSQ),
])
def test_f1_status(text, status):
    assert f1.classify_status(text) == status


@pytest.mark.parametrize("text,status", [
    ("Running", Status.FINISHED), ("Accident", Status.DNF_ACCIDENT), ("DVP", Status.DNF_ACCIDENT),
    ("Engine", Status.DNF_MECHANICAL), ("Fuel Pressure", Status.DNF_MECHANICAL), ("Parked", Status.DNF_OTHER),
])
def test_nascar_status(text, status):
    assert nascar._status(text) == status


def test_motogp_lap_line_flags_after_time():
    lap, t, secs, pit, valid = motogp._parse_lap_line("12 2'06.723 P 27.994 30.612 27.375 40.742 340.6")
    assert (lap, pit, valid) == (12, True, True)
    assert t == pytest.approx(126.723)
    assert secs == pytest.approx([27.994, 30.612, 27.375, 40.742])


def test_motogp_lap_line_rejects_headers():
    assert motogp._parse_lap_line("Lap Lap Time T1 T2 T3 T4 Speed") is None
    assert motogp._parse_lap_line("1st 93") is None


def test_motogp_analysis_qatar_2025():
    """Qatar 2025 MotoGP race: lap counts per rider must match the official classification."""
    lines = json.loads((FIX / "motogp_qat2025_race_analysis_lines.json").read_text())
    laps = motogp.parse_analysis_lines(lines)
    count = collections.Counter(l.number for l in laps)
    assert count["93"] == 22           # Marquez, winner
    assert count["63"] == 22           # Bagnaia
    assert count["36"] == 12           # Mir, includes a pit-lane lap
    assert count["43"] == 9            # Miller
    first = next(l for l in laps if l.number == "93" and l.lap == 1)
    assert first.time_s == pytest.approx(116.166)
    assert sum(first.sectors) == pytest.approx(first.time_s, abs=0.01)
    assert any(l.pit for l in laps if l.number == "36")


def test_to_json_drops_nones_and_enums():
    r = Result(position=None, number="7", competitors=[Competitor("x", "X")], team=None, status=Status.DNF_OTHER)
    j = to_json(r)
    assert j["status"] == "dnf_other" and "position" not in j and "team" not in j


# --- Wikipedia standings matrix ---------------------------------------------
import gzip

from msdata.adapters import alkamel
from msdata.adapters.wikipedia import SERIES as WIKI, WikipediaAdapter, _cell_result
from msdata.wikitable import Cell


def _f2_2025():
    ad = WikipediaAdapter(next(s for s in WIKI if s.id == "f2"))
    html = gzip.decompress((FIX / "wikipedia_f2_2025.html.gz").read_bytes()).decode()
    events, meta = ad._parse(2025, html)
    ad._cache[2025] = (events, {"title": "2025 Formula 2 Championship", "sessions": meta})
    return ad, events


def test_wikipedia_f2_calendar():
    _, events = _f2_2025()
    assert len(events) == 14
    assert events[0].circuit.name == "Albert Park Circuit"
    assert events[0].date == "2025-03-16"
    # Melbourne feature race was cancelled, so only the sprint exists
    assert [s.id for s in events[0].sessions] == ["sprint"]
    assert {s.id for s in events[1].sessions} == {"sprint", "race"}


@pytest.mark.parametrize("session,winner,team", [
    ("sprint", "Pepe Martí", "Campos Racing"),      # Dürksen crossed the line first, then DSQ
    ("race", "Alex Dunne", "Rodin Motorsport"),
])
def test_wikipedia_f2_bahrain(session, winner, team):
    ad, events = _f2_2025()
    ev = events[1]
    d = ad.session(2025, ev, next(s for s in ev.sessions if s.id == session))
    winners = [r for r in d.results if r.position == 1]
    assert len(winners) == 1 and winners[0].competitors[0].name == winner
    assert winners[0].team == team
    positions = [r.position for r in d.results if r.position]
    assert positions == sorted(positions) and len(set(positions)) == len(positions)


@pytest.mark.parametrize("text,expected", [
    ("3", (3, Status.FINISHED, False)), ("1 P", (1, Status.FINISHED, True)),
    ("22†", (22, Status.DNF_OTHER, False)), ("Ret", (None, Status.DNF_OTHER, False)),
    ("DSQ", (None, Status.DSQ, False)), ("C", None), ("", None),
])
def test_wikipedia_cell(text, expected):
    assert _cell_result(Cell(text, False)) == expected


# --- Al Kamel classic CSV ---------------------------------------------------
def test_alkamel_results_csv():
    rows = alkamel._csv((FIX / "imsa_daytona2025_results.csv").read_bytes())
    first = rows[0]
    assert first["NUMBER"] == "7" and first["CLASS"] == "GTP" and first["STATUS"] == "Classified"
    assert first["DRIVER3_SECONDNAME"] == "Nasr"
    assert parse_clock(first["TOTAL_TIME"]) == pytest.approx(24 * 3600 + 38.019)


def test_alkamel_pick_prefers_last_hour_then_official():
    ad = alkamel.AlkamelAdapter(alkamel.SERIES[0])
    files = [
        "Results/x/e/c/202501251340_Race/06_Hour 6/23_Time Cards_Race_Unofficial.CSV",
        "Results/x/e/c/202501251340_Race/24_Hour 24/23_Time Cards_Race.CSV",
        "Results/x/e/c/202501251340_Race/24_Hour 24/03_Results_Race_Unofficial.CSV",
        "Results/x/e/c/202501251340_Race/24_Hour 24/03_Results_Race_Official.CSV",
        "Results/x/e/c/202501251340_Race/23_Hour 23/03_Results_Race_Official.CSV",
    ]
    assert ad._pick(files, "23_time cards").endswith("24_Hour 24/23_Time Cards_Race.CSV")
    assert ad._pick(files, "03_results_").endswith("24_Hour 24/03_Results_Race_Official.CSV")


def test_alkamel_tidy_name():
    assert alkamel._tidy_name("Griffin PEEBLES") == "Griffin Peebles"
    assert alkamel._tidy_name("Louis DELÉTRAZ") == "Louis Delétraz"
    assert alkamel._tidy_name("Nick Tandy") == "Nick Tandy"


def test_alkamel_hour_folders_both_styles():
    ad = alkamel.AlkamelAdapter(alkamel.SERIES[0])
    files = ["R/a/b/c/202510101430_Race/Hour 3/03_Classification_Race.CSV",
             "R/a/b/c/202510101430_Race/Hour 4/03_Classification_Race.CSV"]
    assert "Hour 4" in ad._pick(files, "03_classification_")


def test_indexed_urls_match_country_and_nearby_round_only():
    from msdata.adapters.fia_timing import indexed_urls
    weekends = [{"round": "4", "date": "2022-04-24", "Circuit": {"Location": {"country": "Italy"}}},
                {"round": "16", "date": "2022-09-11", "Circuit": {"Location": {"country": "Italy"}}}]
    doc = lambda rnd, race, kind, d="sectoranalysis": {"url": f"u{rnd}{race}{d}", "round": rnd, "cc": "ita",
                                                      "race": race, "kind": kind, "doc": d, "version": (1, 0)}
    docs = [doc(4, 2, "feature"), doc(4, 2, "feature", "historychart"), doc(4, 1, "sprint", "historychart")]
    # Imola: the sector analysis before the history chart
    assert indexed_urls(docs, 2022, "2022-04-24", "race", weekends) == [
        ("u42sectoranalysis", "sectoranalysis"), ("u42historychart", "historychart")]
    assert indexed_urls(docs, 2022, "2022-04-23", "sprint", weekends) == [("u41historychart", "historychart")]
    # Monza has no documents: Imola's must not stand in for them
    assert indexed_urls(docs, 2022, "2022-09-11", "race", weekends) == []


def test_chart_leader_is_most_laps_then_least_time():
    from msdata.adapters.fia_timing import chart_leader
    from msdata.schema import Lap
    laps = [Lap(number="1", lap=1, time_s=90, elapsed_s=90), Lap(number="1", lap=2, time_s=90, elapsed_s=180),
            Lap(number="7", lap=1, time_s=89, elapsed_s=89), Lap(number="7", lap=2, time_s=92, elapsed_s=181),
            Lap(number="9", lap=1, time_s=80, elapsed_s=80)]
    assert chart_leader(laps) == "1"       # car 9 was quickest but stopped after a lap
    assert chart_leader([]) is None


def test_two_feature_race_documents_are_indexed():
    from msdata.adapters.fia_timing import _DOC
    m = _DOC.search("/sites/default/files/2026_15_aze_f2_r3_timing_featurerace2sectoranalysis_v01.pdf")
    assert m and m.group(5) == "3" and m.group(6) == "feature" and m.group(7) == "sectoranalysis"
    assert _DOC.search("2026_15_aze_f2_r1_timing_sprintracehistorychart_v01.pdf")


# --- Wikipedia: tables that differ from the plain single-seater layout --------------
from msdata.adapters import wikipedia as wiki   # noqa: E402
from msdata.wikitable import tables_with_context   # noqa: E402


def _tbl(rows):
    """rows of cells; a cell is text, or (text, attrs) with attrs like 'rowspan="2"'; '!' prefix = header."""
    out = ["<table>"]
    for row in rows:
        out.append("<tr>")
        for c in row:
            text, attrs = c if isinstance(c, tuple) else (c, "")
            tag = "th" if text.startswith("!") else "td"
            out.append(f"<{tag} {attrs}>{text.lstrip('!')}</{tag}>")
        out.append("</tr>")
    return "".join(out) + "</table>"


def _h(level, text):
    return f'<h{level} id="{text.replace(" ", "_")}">{text}</h{level}>'


def _series(sid):
    return wiki.WikipediaAdapter(next(s for s in wiki.SERIES if s.id == sid))


def _session(ad, season, html, rnd, sid="race"):
    events, sessions = ad._parse(season, html)
    ad._cache[season] = (events, {"title": "t", "sessions": sessions})
    ev = next(e for e in events if e.round == rnd)
    return ad.session(season, ev, next(s for s in ev.sessions if s.id == sid))


SUPERCARS = (
    _h(2, "Teams and drivers") + _tbl([
        [("!Championship entries", 'colspan="4"')],
        ["!Team", "!No.", "!Driver name", "!Rounds"],
        ["Triple Eight", "88", "Broc Feeney", "All"],
        ["Grove Racing", "19", "Matt Payne", "All"]])
    + _h(2, "Calendar") + _tbl([
        ["!Round", "!Circuit", "!Dates"],
        ["1", "Sydney Motorsport Park", "20–22 February"],
        ["2", "Mount Panorama", "8–11 October"]])
    + _h(2, "Results and standings") + _h(3, "Drivers championship") + _tbl([
        [("!Pos", 'rowspan="2"'), ("!Driver", 'rowspan="2"'), ("!No.", 'rowspan="2"'), ("!Sprint Cup", 'colspan="2"'),
         ("!", 'rowspan="2"'), "!Enduro Cup", ("!Pen.", 'rowspan="2"'), ("!Points", 'rowspan="2"')],
        [("!SMP", 'colspan="2"'), "!BAT"],
        ["!1", "Broc Feeney", "88", "1", "6", "!", "2", "0", "!5388"],
        ["!2", "Matt Payne", "19", "4", "3", "!", "1", "25", "!5345"]])
    + _h(3, "Teams championship") + _tbl([
        ["!Pos.", "!Team", "!No.", "!SMP", "!Points"],
        [("!1", 'rowspan="2"'), ("Triple Eight", 'rowspan="2"'), "88", "1", ("!9000", 'rowspan="2"')],
        ["87", "5"],
        ["!2", "Grove Racing", "19", "4", "!7000"]]))


def test_wikipedia_penalty_and_divider_columns_are_not_races():
    ad = _series("supercars")
    events, sessions = ad._parse(2026, SUPERCARS)
    # two meetings: the empty divider and the penalty column add none
    assert [(e.round, e.date, len(e.sessions)) for e in events] == [(1, "2026-02-22", 2), (2, "2026-10-11", 1)]
    d = _session(ad, 2026, SUPERCARS, 2)
    assert [(r.position, r.number, r.team) for r in d.results] == [(1, "19", "Grove Racing"), (2, "88", "Triple Eight")]


def test_wikipedia_official_points_and_teams():
    ad = _series("supercars")
    events, sessions = ad._parse(2026, SUPERCARS)
    ad._cache[2026] = (events, {"title": "2026 Supercars Championship", "sessions": sessions})
    table = ad.standings(2026)
    drivers = table["classes"][0]["drivers"]
    assert [(r["position"], r["drivers"][0]["id"], r["number"], r["team"], r["points"]) for r in drivers] == [
        (1, "broc-feeney", "88", "Triple Eight", 5388.0), (2, "matt-payne", "19", "Grove Racing", 5345.0)]
    assert table["classes"][0]["teams"] == [{"position": 1, "team": "Triple Eight", "points": 9000.0},
                                            {"position": 2, "team": "Grove Racing", "points": 7000.0}]
    assert table["source_url"].endswith("/2026_Supercars_Championship")


WEC = (
    _h(2, "Calendar") + _tbl([["!Rnd", "!Circuit", "!Date"], ["1", "Imola", "19 April"]])
    + _h(2, "Entries") + _h(3, "Hypercar") + _tbl([
        ["!Entrant", "!No.", "!Drivers", "!Rounds"],
        [("Toyota Racing", 'rowspan="2"'), ("8", 'rowspan="2"'), "Sébastien Buemi", "All"], ["Brendon Hartley", "All"]])
    + _h(3, "LMGT3") + _tbl([
        ["!Entrant", "!No.", "!Drivers", "!Rounds"],
        ["TF Sport", "33", "Jonny Edgar", "All"], ["Garage 59", "10", "Ben Barker", "All"]])
    + _h(2, "Results and standings") + _h(3, "Hypercar World Endurance Drivers' Championship") + _tbl([
        ["!Pos.", "!Driver", "!Team", "!IMO", "!Points"],
        ["!1", "Sébastien Buemi", "Toyota Racing", "1", "!25"],
        ["!1", "Brendon Hartley", "Toyota Racing", "1", "!25"]])
    + _h(3, "FIA Endurance Trophy for LMGT3 Drivers") + _tbl([
        ["!Pos.", "!Driver", "!Team", "!IMO", "!Points"],
        ["!1", "Jonny Edgar", "TF Sport", "1", "!25"],
        ["!2", "Benjamin Barker", "Garage 59", "2", "!18"]]))


def test_wikipedia_one_row_per_car_with_numbers_from_every_class_list():
    d = _session(_series("wec"), 2026, WEC, 1)
    rows = [(r.car_class, r.number, r.position, [c.name for c in r.competitors], r.team) for r in d.results]
    assert rows == [("Hypercar", "8", 1, ["Sébastien Buemi", "Brendon Hartley"], "Toyota Racing"),
                    ("LMGT3", "33", 1, ["Jonny Edgar"], "TF Sport"),
                    ("LMGT3", "10", 2, ["Benjamin Barker"], "Garage 59")]   # listed as "Ben Barker"


GTWC = (
    _h(2, "Calendar") + _tbl([["!Round", "!Circuit", "!Date", "!Series"],
                              ["1", "Paul Ricard", "10–12 April", "Endurance"],
                              ["2", "Brands Hatch", "2–3 May", "Sprint"],
                              ["3", "Spa", "25–28 June", "Endurance"]])
    + _h(2, "Entries") + _h(3, "Sprint Cup") + _tbl([
        ["!Team", "!No.", "!Drivers", "!Rounds"], ["Winward Racing", "48", "Lucas Auer", "All"],
        ["Winward Racing", "48", "Maro Engel", "All"]])
    + _h(3, "Endurance Cup") + _tbl([
        ["!Team", "!No.", "!Drivers", "!Rounds"], ["Mercedes-AMG Team Mann-Filter", "4", "Lucas Auer", "All"],
        ["Mercedes-AMG Team Mann-Filter", "4", "Maro Engel", "All"],
        ["Mercedes-AMG Team Mann-Filter", "4", "Luca Stolz", "All"]])
    + _h(2, "Results and standings") + _h(3, "Overall") + _tbl([
        [("!Pos.", 'rowspan="2"'), ("!Drivers", 'rowspan="2"'), ("!Team", 'rowspan="2"'), "!LEC",
         ("!BRH", 'colspan="2"'), ("!SPA", 'colspan="3"'), ("!Points", 'rowspan="2"')],
        ["!", "!S1", "!S2", "!6hrs", "!12hrs", "!24hrs"],
        [("!1", 'rowspan="2"'), ("Lucas Auer<br>Maro Engel", 'rowspan="2"'), "Mercedes-AMG Team Mann-Filter",
         "2", "", "", "3", "4", "1", ("!131.5", 'rowspan="2"')],
        ["Winward Racing", "", "6", "3", "", "", ""],
        ["!4", "Luca Stolz", "Mercedes-AMG Team Mann-Filter", "2", "", "", "3", "4", "1", "!77"]]))


def test_wikipedia_crew_with_a_row_per_team_and_scoring_at_hour_marks():
    ad = _series("gtwc-europe")
    events, _ = ad._parse(2026, GTWC)
    # Spa is one race: its 6 h and 12 h columns are standings, not finishes
    assert [(e.round, [s.id for s in e.sessions]) for e in events] == [(1, ["race"]), (2, ["race1", "race2"]), (3, ["race"])]
    sprint = _session(ad, 2026, GTWC, 2, "race2")
    assert [(r.position, r.number, r.team, [c.name for c in r.competitors]) for r in sprint.results] == [
        (3, "48", "Winward Racing", ["Lucas Auer", "Maro Engel"])]
    spa = _session(ad, 2026, GTWC, 3)
    # the endurance car, with the third driver's own row folded into it
    assert [(r.position, r.number, r.team, [c.name for c in r.competitors]) for r in spa.results] == [
        (1, "4", "Mercedes-AMG Team Mann-Filter", ["Lucas Auer", "Maro Engel", "Luca Stolz"])]


def test_wikipedia_calendar_with_a_row_per_race_and_a_summer_finale():
    html = (_h(2, "Calendar") + _tbl([["!Round", "!Circuit", "!Date"],
                                      ["1", "São Paulo", "6 December"], ["2", "Jeddah", "13 February"],
                                      ["3", "Jeddah", "14 February"], ["4", "London", "16 August"]])
            + _h(2, "Results and standings") + _h(3, "Drivers' Championship") + _tbl([
                [("!Pos.", 'rowspan="2"'), ("!Driver", 'rowspan="2"'), "!SAO", ("!JED", 'colspan="2"'), "!LDN",
                 ("!Points", 'rowspan="2"')],
                ["!", "!R1", "!R2", "!"],
                ["!1", "Pascal Wehrlein", "1", "2", "1", "3", "!169"],
                ["!2", "Jake Dennis", "2", "1", "2", "1", "!164"]]))
    events, _ = _series("formula-e")._parse(2026, html)
    assert [(e.round, e.date, e.circuit.name) for e in events] == [
        (1, "2025-12-06", "São Paulo"), (2, "2026-02-14", "Jeddah"), (3, "2026-08-16", "London")]


def test_wikipedia_pick_entry_follows_the_rounds_column():
    entries = {"Sam Bird": [{"team": "McLaren", "number": "8", "rounds": {1, 2, 3}, "scope": "entries"},
                            {"team": "Envision", "number": "4", "rounds": {6}, "scope": "entries"}]}
    assert wiki.pick_entry(entries, ["Sam Bird"], 6)["number"] == "4"
    assert wiki.pick_entry(entries, ["Sam Bird"], 2)["number"] == "8"
    assert wiki.pick_entry(entries, ["Sam Bird"], 9)["number"] == "8"       # no list covers it: the first
    assert wiki.pick_entry(entries, ["Nobody"], 1) == {"team": None, "number": None}
    assert wiki._rounds("1–3, 7") == {1, 2, 3, 7} and wiki._rounds("All") is None


def test_wikitable_cell_holding_a_table_keeps_its_place_in_the_row():
    html = _h(2, "Teams and drivers") + (
        "<table><tr><th>Team</th><th>No.</th><th>Driver</th></tr>"
        "<tr><td><table><tr><td></td><td>Team Abt Sportsline</td></tr></table></td><td>3</td>"
        "<td>Kelvin van der Linde</td></tr></table>")
    (_, t), = tables_with_context(html)
    assert [c.text for c in t[1]] == ["Team Abt Sportsline", "3", "Kelvin van der Linde"]


def test_standings_table_beats_a_longer_legend_beside_it():
    legend = _tbl([["!Race key", "!Race key"]] + [["Gold", "Winner"]] * 6)
    matrix = _tbl([["!Pos.", "!Rider", "!FRA", "!Points"], ["!1", "Alessandro Zaccone", "1", "!25"]])
    html = _h(2, "Riders standings") + f"<table><tr><td>{legend}</td><td>{matrix}</td></tr></table>"
    (_, t), = tables_with_context(html)
    assert t[0][1].text == "Rider"


# --- build: which saved sessions are refetched ------------------------------------
def test_saved_session_is_refetched_when_its_source_or_version_changes(tmp_path):
    from msdata import build

    class A:
        version = 4

    class B:
        version = 2
    p = tmp_path / "race.json"
    assert not build.is_current(p, A())                       # nothing saved yet
    p.write_text(json.dumps({"adapter_version": 3}))
    assert not build.is_current(p, A())                       # written by an older version
    assert build.is_current(p, B())                           # files from before the source was recorded
    p.write_text(json.dumps({"adapter_version": 4, "adapter": "A"}))
    assert build.is_current(p, A())
    assert not build.is_current(p, B())                       # another source answers this season now


def _bend(waters_finish):
    races = ["!R%d" % i for i in range(1, 7)]
    return (_h(2, "Calendar") + _tbl([["!Round", "!Circuit", "!Dates"], ["1", "Sydney", "20–22 February"],
                                      ["2", "The Bend", "11–13 September"]])
            + _h(2, "Results and standings") + _h(3, "Drivers championship") + _tbl([
                [("!Pos", 'rowspan="2"'), ("!Driver", 'rowspan="2"'), ("!No.", 'rowspan="2"'), ("!SMP", 'colspan="6"'),
                 "!BEN", ("!Points", 'rowspan="2"')],
                races + ["!"],
                ["!1", "Thomas Randle", "55", "1", "2", "1", "2", "1", "2", "11", "!900"],
                ["!2", "Cameron Waters", "6", "2", "1", "2", "1", "2", "1", waters_finish, "!880"],
                ["!30", "Reuben Goodall", "5", "", "", "", "", "", "", "11", "!60"]]))


def test_wikipedia_supercars_codriver_joins_the_car_on_the_same_position():
    d = _session(_series("supercars"), 2026, _bend("12"), 2)
    assert [(r.position, r.number, [c.name for c in r.competitors]) for r in d.results] == [
        (11, "55", ["Thomas Randle", "Reuben Goodall"]), (12, "6", ["Cameron Waters"])]
    # three rows on one place say nothing about who shared a car: left alone
    d = _session(_series("supercars"), 2026, _bend("11"), 2)
    assert [(r.number, [c.name for c in r.competitors]) for r in d.results] == [
        ("55", ["Thomas Randle"]), ("6", ["Cameron Waters"]), ("5", ["Reuben Goodall"])]
