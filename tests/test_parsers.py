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
