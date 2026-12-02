import json
from msdata.stats import passes, lap1_positions, season_stats


def lap(n, k, t, **kw):
    return {"number": n, "lap": k, "time_s": t, **kw}


def test_pass_counted_once_on_track():
    # B is behind A after lap 1 and ahead after lap 2: one pass by B.
    laps = [lap("A", 1, 90.0), lap("B", 1, 90.5), lap("A", 2, 90.0), lap("B", 2, 89.0),
            lap("A", 3, 90.0), lap("B", 3, 90.0)]
    assert passes(laps, None) == {"A": (0, 1), "B": (1, 0)}
    assert lap1_positions(laps) == {"A": 1, "B": 2}


def test_pit_stop_is_not_an_overtake():
    laps = [lap("A", 1, 90.0), lap("B", 1, 90.5), lap("A", 2, 115.0, pit=True), lap("B", 2, 90.0),
            lap("A", 3, 90.0), lap("B", 3, 90.0), lap("A", 4, 90.0), lap("B", 4, 90.0)]
    assert passes(laps, None) == {"A": (0, 0), "B": (0, 0)}


def test_other_class_is_ignored():
    laps = [lap("P", 1, 90.0), lap("G", 1, 89.0), lap("P", 2, 80.0), lap("G", 2, 89.0)]
    assert passes(laps, None, {"P": "GTP", "G": "GTD"}) == {"P": (0, 0), "G": (0, 0)}


def test_sector_lines_add_crossings():
    s = [30.0, 30.0, 30.0]
    laps = [lap("A", 1, 90.0, sectors=s), lap("B", 1, 90.2, sectors=[30.1, 30.05, 30.05]),
            lap("A", 2, 90.0, sectors=s), lap("B", 2, 89.9, sectors=[29.7, 30.0, 30.2])]
    # B gets ahead at the first sector line of lap 2 and A is back in front at the finish line:
    # only the sector lines can see that exchange.
    assert passes(laps, 3) == {"A": (1, 1), "B": (1, 1)}
    assert passes(laps, None) == {"A": (0, 0), "B": (0, 0)}


def test_season_file(tmp_path):
    d = tmp_path / "x" / "2025"
    (d / "01-a").mkdir(parents=True)
    (d / "calendar.json").write_text(json.dumps({"series": "x", "season": 2025, "events": [
        {"id": "01-a", "round": 1, "name": "A GP"}]}))
    res = [{"position": 1, "number": "7", "competitors": [{"id": "d7", "name": "Seven"}], "team": "T", "status": "finished", "grid": 2, "points": 25},
           {"position": None, "number": "9", "competitors": [{"id": "d9", "name": "Nine"}], "team": "U", "status": "dnf_accident", "grid": 1}]
    laps = [lap("9", 1, 90.0), lap("7", 1, 90.4), lap("9", 2, 90.0), lap("7", 2, 89.0)]
    (d / "01-a" / "race.json").write_text(json.dumps({"results": res, "laps": laps}))
    out = season_stats(d)
    seven = out["drivers"][0]
    assert (seven["name"], seven["wins"], seven["podiums"], seven["passes_made"], seven["lap1_net"]) == ("Seven", 1, 1, 1, 0)
    nine = out["drivers"][1]
    assert nine["retirements"] == 1 and nine["passed_by"] == 1 and nine["avg_finish"] is None


def test_recent_race_without_laps_is_refetched(tmp_path):
    import datetime as dt
    from types import SimpleNamespace as NS
    from msdata.build import _missing_laps
    from msdata.schema import SessionType
    ad = NS(info=NS(capabilities=NS(laps=True)))
    race = NS(type=SessionType.RACE)
    recent = NS(date=(dt.date.today() - dt.timedelta(days=6)).isoformat())
    old = NS(date="2020-01-01")
    p = tmp_path / "race.json"
    p.write_text('{"results": [1], "laps": []}')
    assert _missing_laps(p, ad, race, recent)
    assert not _missing_laps(p, ad, race, old)
    assert not _missing_laps(p, ad, NS(type=SessionType.QUALIFYING), recent)
    p.write_text('{"results": [1], "laps": [{"lap": 1}]}')
    assert not _missing_laps(p, ad, race, recent)


def test_fia_document_names_and_lap_rebuild():
    from msdata.adapters.fia_timing import candidate_urls, to_laps
    weekends = [{"round": "23", "date": "2025-11-30", "Circuit": {"Location": {"country": "Qatar"}}},
                {"round": "24", "date": "2025-12-07", "Circuit": {"Location": {"country": "UAE"}}}]
    urls = candidate_urls(2025, "2025-11-30", "f2", "race", weekends)
    assert urls[0].endswith("/2025_23_qat_f2_r2_timing_featureracesectoranalysis_v01.pdf")
    assert candidate_urls(2025, "2025-11-29", "f3", "sprint", weekends)[0].endswith(
        "2025_23_qat_f3_r1_timing_sprintracesectoranalysis_v01.pdf")
    cars = {"1": {"name": "A", "laps": [(1, None, 34.0, 30.0, None, "15:15:30", False),
                                        (2, 37.0, 34.0, 30.0, 101.0, None, False)]},
            "2": {"name": "B", "laps": [(1, None, 34.2, 30.1, None, "15:15:31", False),
                                        (2, 37.5, 34.0, 30.0, 101.5, None, False)]}}
    laps = {(l.number, l.lap): l for l in to_laps(cars)}
    assert laps[("2", 1)].elapsed_s - laps[("1", 1)].elapsed_s == 1.0
    assert laps[("1", 2)].sectors == [37.0, 34.0, 30.0]
    assert laps[("1", 2)].elapsed_s == laps[("1", 1)].elapsed_s + 101.0


def test_indycar_status_and_clock():
    from msdata.adapters.indycar import _clock, _status
    from msdata.schema import Status
    assert _status("Running") == Status.FINISHED
    assert _status("Contact") == Status.DNF_ACCIDENT
    assert _status("Mechanical") == Status.DNF_MECHANICAL
    assert abs(_clock("02:01:06.0311") - 7266.0311) < 1e-6


def test_has_laps(tmp_path):
    from msdata.build import _has_laps, _seasons_with_laps
    p = tmp_path / "s" / "2025" / "e" / "race.json"
    p.parent.mkdir(parents=True)
    p.write_text('{"results": [1], "laps": []}')
    assert not _has_laps(p)
    p.write_text('{"results": [1], "laps": [{"lap": 1}]}')
    assert _has_laps(p)
    (tmp_path / "s" / "2025" / "calendar.json").write_text('{"events": [{"sessions": [{"id": "race", "laps": true}]}]}')
    assert _seasons_with_laps(tmp_path / "s") == {2025}


def test_fallback_guard_only_applies_to_fallback_adapters():
    from msdata.build import fallback_only

    class Plain:
        pass

    class Fb:
        def __init__(self):
            self.primary, self.fallback = object(), object()
            self._used = {2025: self.fallback, 2026: self.primary}

    assert not fallback_only(Plain(), 2026)   # F1, MotoGP, ...: never skipped
    fb = Fb()
    assert fallback_only(fb, 2025) and not fallback_only(fb, 2026) and not fallback_only(fb, 2024)


def test_cache_keeps_documents_and_past_seasons_only():
    from msdata.http import is_stable
    assert is_stable("https://resources.motogp.com/files/results/2026/VAL/MotoGP/RAC/Analysis.pdf", 2026)
    assert is_stable("https://api.jolpi.ca/ergast/f1/2019/5/laps.json?limit=2000", 2026)
    assert not is_stable("https://api.jolpi.ca/ergast/f1/2026.json?limit=100", 2026)
    assert not is_stable("https://api.motogp.pulselive.com/motogp/v1/results/events?seasonUuid=abc", 2026)
    assert is_stable("https://en.wikipedia.org/w/api.php?page=2019_Formula_2_Championship", 2026)
    # digits inside an ID are not a year
    assert not is_stable("https://api.motogp.pulselive.com/motogp/v1/results/session/"
                         "d7a89423-9dfe-40c1-b374-5021c27c1906/classification?test=false", 2026)
