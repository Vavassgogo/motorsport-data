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
