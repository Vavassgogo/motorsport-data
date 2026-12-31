"""Every race gets a replay: real timing first, then approximations that say what is real."""
import json

import pytest

from msdata import approx, replays
from msdata.replays import adac, archive, match, sources, suzuka
from msdata.schema import (Circuit, Competitor, Event, Lap, Result, SessionData, SessionRef, SessionType, Status)
from msdata.util import slug

RACE = SessionRef("race", SessionType.RACE, "Race")


def res(pos, num, name, cls=None, status=Status.FINISHED, **kw):
    return Result(position=pos, number=num, competitors=[Competitor(slug(name), name)], team="T", status=status, car_class=cls, **kw)


def data(results, series="btcc", ref=RACE):
    return SessionData(series=series, season=2025, event_id="01-x", session=ref, results=results)


# --- approximation -----------------------------------------------------------------------
def by_lap(laps, n):
    return [lp.number for lp in sorted((lp for lp in laps if lp.lap == n), key=lambda lp: lp.elapsed_s)]


def test_checkpoints_are_hit_exactly():
    e = [approx.Entry("1", None, 100, 10800.0, True, [(30, 3600.0), (70, 7300.0)]),
         approx.Entry("2", None, 100, 10830.0, True, [(30, 3590.0), (70, 7280.0)]),
         approx.Entry("3", None, 98, None, True, [(30, 3650.0), (68, 7305.0)])]
    b = approx.build(e, 100, 10800.0)
    assert b.real == ["order", "gaps", "checkpoints"]
    at = {(lp.number, lp.lap): lp.elapsed_s for lp in b.laps}
    assert at["1", 30] == 3600.0 and at["2", 70] == 7280.0 and at["1", 100] == 10800.0 and at["2", 100] == 10830.0
    assert by_lap(b.laps, 30)[:2] == ["2", "1"] and by_lap(b.laps, 100) == ["1", "2"]
    assert 10800.0 < at["3", 98] < 10800.0 + 108.0            # flagged within a lap of the winner
    for n in "123":
        t = [lp.elapsed_s for lp in sorted((x for x in b.laps if x.number == n), key=lambda x: x.lap)]
        assert all(x < y for x, y in zip(t, t[1:]))


def test_order_only_race_keeps_the_order_and_says_so():
    d = data([res(1, "5", "A A"), res(2, "9", "B B"), res(3, "7", "C C"), res(None, "8", "D D", status=Status.DNF_OTHER),
              res(None, "4", "E E", status=Status.DNF_OTHER), res(None, "3", "F F", status=Status.DNS)])
    assert match.apply_order(d, 20, 90.0, "a usual distance")
    assert d.approximate and d.approx_real == ["order"]
    assert by_lap(d.laps, 20) == ["5", "9", "7"] and {lp.number for lp in d.laps} == {"5", "9", "7", "8", "4"}
    assert max(lp.lap for lp in d.laps if lp.number == "8") > max(lp.lap for lp in d.laps if lp.number == "4")
    assert "starting order" in d.notes[0] and "a usual distance" in d.notes[1]


# --- finding the right race ------------------------------------------------------------------
def test_the_race_is_found_by_its_order_and_figures_are_copied():
    names = ["Ann Lee", "Bob Ray", "Cy Fox", "Di Orr", "Ed Poe", "Flo Quin"]
    results = [res(i, str(i), n) for i, n in enumerate(names, start=1)]
    def rows(order):
        return [match.Row(str(k), slug(names[k - 1]), pos=i, laps=10, time_s=900.0 + i, grid=7 - i) for i, k in enumerate(order, start=1)]
    tables = [match.Table("u1", "Race 1", rows([6, 5, 4, 3, 2, 1])), match.Table("u2", "Race 2", rows([1, 2, 3, 4, 6, 5]))]
    d = data(results)
    assert match.best(results, tables).title == "Race 2"
    assert match.apply(d, tables[1])
    assert d.approx_real == ["order", "grid", "gaps"] and d.source_urls == ["u2"]
    assert results[0].time_s == 901.0 and results[1].gap_s == 1.0 and results[0].grid == 6
    assert match.best(results, tables[:1]) is None


def test_a_stand_in_under_another_drivers_number_is_matched_by_name():
    results = [res(1, "7", "Ann Lee"), res(2, "7", "Bob Ray"), res(3, "3", "Cy Fox")]
    link = match.pair(results, [match.Row("7", "ann-lee"), match.Row("12", "robert-ray"), match.Row("44", "b-ray"), match.Row("3", "")])
    assert link[id(results[0])].number == "7" and link[id(results[1])].number == "44" and link[id(results[2])].number == "3"


# --- sources ------------------------------------------------------------------------------------
@pytest.mark.parametrize("text,value", [
    ("1:15’39.871", 4539.871), ("57’16.766", 3436.766), ("1h02’19.412", 3739.412), ("6:01:33.199‡", 21693.199),
    ("+4.651", 4.651), ("+1:02.3", 62.3), ("26:43.327", 1603.327), ("+ 1 LAP", None), ("+7 laps", None), ("DNF", None), ("191", None)])
def test_race_times_as_printed(text, value):
    assert sources.clock(text) == value


def test_touringcars_page():
    def row(pos, nr, driver, lap, time, gd):
        p = f"<span class='circled'>{pos}</span>"
        return (f"<div class='tb-row'><div class='wrapper'><div class='column pos'>{p}</div><div class='column nr'><span>{nr}</span></div>"
                f"<div class='column driver'><div><a href='driver.php?name=x'>{driver}</a></div></div>"
                f"<div class='column laps'>{lap}</div><div class='column time'>{time}</div><div class='column gd' title='g'>{gd}</div></div></div>")
    html = "<h1 class='t'>BTCC 2025 » Brands Hatch Indy Round 5 Results</h1><div class=\"tb-row header\">P</div>" + \
        row(1, 2, "Daryl DE LEON", 27, "26:43.327", 7) + row(2, 33, "Adam MORGAN", 27, "3.641", 4) + \
        row(3, 123, "Daniel LLOYD", 26, "+ 1 LAP", 9) + row("R", 27, "Dan CAMMISH", 12, "DNF", 5)
    title, rows = sources.touringcars_race(html)
    assert title.startswith("BTCC 2025")
    assert [(r.number, r.driver, r.pos, r.laps, r.grid, r.finished) for r in rows] == [
        ("2", "daryl-de-leon", 1, 27, 7, True), ("33", "adam-morgan", 2, 27, 4, True),
        ("123", "daniel-lloyd", 3, 26, 9, True), ("27", "dan-cammish", None, 12, 5, False)]
    assert rows[1].time_s == pytest.approx(1606.968) and rows[2].time_s is None


def test_superformula_headings_change_and_qualifying_gives_the_grid():
    def table(rows):
        return "<table>" + "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows) + "</table>"
    q = [["Pos.", "No.", "Driver", "Q1", "Q2"]] + [[i, 20 - i, "x", "1’30.0", "1’29.0"] for i in range(1, 10)]
    r = [["Pos.", "No.", "Driver", "Laps", "TotalTime", "Delay", "Gap", "Best Time", "Lap"],
         ["1", "11", "x", "31", "53’45.819", "", "", "1’41.4", "2"], ["2", "12", "x", "31", "53’51.279", "5.460", "5.460", "1’41.5", "9"]]
    r += [[i, 10 + i, "x", "30", "52’00.0", "1Lap", "", "", ""] for i in range(3, 9)]
    (rows,) = sources.superformula_rows(table(q) + table(r))
    assert rows[0].number == "11" and rows[0].grid == 9 and rows[1].time_s == pytest.approx(3231.279) and rows[2].time_s is None


def test_scanned_super_formula_sheets_are_consistent():
    for season, n in ((2022, 10), (2023, 1)):
        got = sources.superformula_scans(season)
        assert len(got) == n
        for t in got:
            times = [r.time_s for r in t.rows if r.time_s]
            assert times == sorted(times) and 21 <= len(t.rows) <= 22 and len({r.number for r in t.rows}) == len(t.rows)


def test_gt_world_challenge_lengths_grid_and_checkpoints():
    head = ["Pos", "Car #", "Class", "Drivers", "Team", "Car", "Time", "Laps", "Gap"]
    def t(rows):
        return sources.gtwc_rows([head] + rows)
    cars = [str(n) for n in range(1, 8)]
    final = t([[str(i), n, "Pro Cup", f"D{n} A, D{n} B", "T", "GT3", "1:46.0", "84", "" if i == 1 else f"{i * 5}.500"] for i, n in enumerate(cars, 1)]
              + [["NC", "92", "Gold Cup", "X Y", "T", "GT3", "1:49.0", "13", "-2:24:25.790"]])
    half = t([[str(i), n, "Pro Cup", "", "T", "GT3", "1:46.0", "39", "" if i == 1 else "1.409"] for i, n in enumerate(reversed(cars), 1)])
    rows = sources.gtwc_table(final, [(1.5, half)], half)
    assert rows[0].time_s == 10800.0 and rows[1].time_s == 10810.5 and rows[0].names == ["D1 A", "D1 B"]
    assert rows[6].marks == [(39, 5400.0)] and rows[0].marks == [(39, 5401.409)] and rows[6].grid == 1
    assert rows[7].finished is False and rows[7].laps == 13
    assert sources._hours("Main Race after 1h 30 ") == 1.5 and sources._hours("Main Race after 0.5 h") == 0.5
    assert sources._hours("Main Race after 23 hours") == 23 and sources._hours("Main Race") is None


def test_f1_academy_results():
    ses = {"SessionType": "RESULT", "SessionName": "Race 1", "Results": [
        {"FinishPosition": i, "CarNumber": i, "LapsCompleted": 17 if i < 7 else 16, "TimeOrFinishReason": f"27:0{i}.000",
         "DriverForename": "A", "DriverSurname": f"B{i}", "ResultStatus": None} for i in range(1, 8)]}
    rows = sources.f1academy_rows(ses)
    assert rows[0].time_s == 1621.0 and rows[6].laps == 16 and rows[6].time_s is None and rows[6].finished
    assert sources.f1academy_rows({**ses, "SessionType": "PRACTICE", "SessionName": "Free Practice"}) == []


# --- Suzuka lap sheets ------------------------------------------------------------------------------
def test_suzuka_lap_sheet():
    laps = suzuka.parse("""No 1 Best Time 1'39.191 210.757 km/h
Name Sho Tsuboi Total Time 55'05.735 31 Laps
Lap Passing Time Lap Time Sec1 Sec2 Sec3 Sec4 km/h
30.368 17.266 37.893 19.200 283.355
1. 1'44.727
1'40.598 (25) 27.651 16.493 37.490 18.964 279.745
2. 3'25.325
2'15.310 (28) 1'00.619 17.363 38.442 18.886 282.444
3. 5'40.635 Pit
No 38 Best Time 1'40.000
31.000 17.500 38.000 19.500 280.000
1. 1'46.000""".splitlines())
    assert [(lp.number, lp.lap, lp.elapsed_s, lp.time_s, lp.pit) for lp in laps] == [
        ("1", 1, 104.727, 104.727, False), ("1", 2, 205.325, 100.598, False), ("1", 3, 340.635, 135.31, True), ("38", 1, 106.0, 106.0, False)]
    assert laps[2].sectors == [60.619, 17.363, 38.442, 18.886]


# --- the endurance archive ----------------------------------------------------------------------------
FILES = ["data/wec/2024/04-le-mans/202406140900-race-laps.csv", "data/wec/2024/04-le-mans/202406151600-race-hour-24-laps.csv",
         "data/wec/2022/01-sebring/202203181200-race-laps.csv", "data/wec/2024/04-le-mans/202406151600-race-hour-24-results.csv",
         "data/alms/2024/01-sepang/202312021400-race-201-hour-4-laps.csv", "data/alms/2024/01-sepang/202312031400-race-202-hour-4-laps.csv",
         "data/wec/2024/02-imola/202404201630-race-201-laps.csv"]


def test_archive_picks_the_main_race_not_its_support_races():
    assert archive.candidates(FILES, "wec", "2024-06-16") == [FILES[1]]
    assert archive.candidates(FILES, "wec", "2022-03-18") == [FILES[2]]
    assert archive.candidates(FILES, "alms", "2023-12-03") == FILES[4:6]
    assert archive.candidates(FILES, "elms", "2024-06-16") == []


def test_archive_laps_and_cars_outside_the_championship(monkeypatch):
    lap = "NUMBER, LAP_NUMBER, LAP_TIME, CROSSING_FINISH_LINE_IN_PIT, S1, S2, S3, ELAPSED,DRIVER_NAME,CLASS,TEAM,MANUFACTURER,FLAG_AT_FL\n"
    rows = []
    for num, name, cls, secs in (("83", "Robert KUBICA", "HYPERCAR", 200), ("8", "Brendon HARTLEY", "HYPERCAR", 201), ("99", "Gus GUEST", "HYPERCAR", 202),
                                 ("22", "Oliver JARVIS", "LMP2", 210)):
        for n in (1, 2, 3):
            t = secs * n
            rows.append(f"{num},{n},{secs // 60}:{secs % 60:02d}.000,{'B' if n == 2 else ''},30.0,40.0,50.0,{t // 60}:{t % 60:02d}.000,{name},{cls},Team,Make,GF")
    monkeypatch.setattr(archive, "_listing", FILES[:3])
    monkeypatch.setattr(archive, "fetch", lambda url: (lap + "\n".join(rows)).encode())
    d = data([res(1, "083", "Robert Kubica", "Hypercar"), res(2, "8", "Brendon Hartley", "Hypercar")], "wec")
    assert archive.fill(d, "2024-06-16")
    assert d.approximate is None and len(d.laps) == 12 and d.laps[1].pit and d.laps[0].sectors == [30.0, 40.0, 50.0]
    assert [(r.number, r.position, r.car_class, r.guest, r.laps) for r in d.results] == [
        ("083", 1, "Hypercar", None, 3), ("8", 2, "Hypercar", None, 3), ("99", 3, "Hypercar", True, 3), ("22", 1, "LMP2", True, 3)]


# --- the whole chain ----------------------------------------------------------------------------------------
def test_fill_never_leaves_a_race_without_a_replay(monkeypatch):
    monkeypatch.setattr(replays, "tables", lambda *a: (_ for _ in ()).throw(RuntimeError("site down")))
    ev = Event("01-x", 1, "X", Circuit("x", "X"), "2025-05-11", [RACE])
    d = data([res(1, "5", "A A"), res(2, "9", "B B"), res(3, "7", "C C")])
    replays.fill(None, 2025, ev, RACE, d)
    assert d.laps and d.approx_real == ["order"]
    timed = data([res(1, "5", "A A")])
    timed.laps = [Lap("5", 1, 90.0)]
    replays.fill(None, 2025, ev, RACE, timed)
    assert len(timed.laps) == 1 and timed.approximate is None


def test_build_retries_weak_replays_but_not_forever(tmp_path):
    from msdata import build
    p = tmp_path / "race.json"
    ev = Event("01-x", 1, "X", Circuit("x", "X"), "2020-05-11", [RACE])
    def saved(**kw):
        p.write_text(json.dumps({"laps": [{"number": "1", "lap": 1}], "replays": replays.VERSION, "approximate": True, **kw}))
        return build._needs_replay(p, "btcc", RACE, ev)
    assert saved(approx_real=["order"], replay_tries=1)
    assert not saved(approx_real=["order"], replay_tries=build.REPLAY_TRIES)
    assert not saved(approx_real=["order", "gaps"], replay_tries=1)
    assert not saved(approximate=None)
    assert saved(replays=0, approx_real=["order", "gaps"])
    saved(approx_real=["order", "grid", "gaps"])
    worse = data([])
    worse.approximate, worse.approx_real = True, ["order"]
    assert build.weaker(worse, p)


# --- DTM timing sheets (ADAC), starting grids ------------------------------------------
def test_adac_laps_in_two_columns():
    lines = ["Lap Chart", "LAP 1 11 48 .3", "Pit Stops",
             "3 Kelvin van der Linde 13:53:18.276 20:48.314 2 13:53:51.581 21:21.619 5.5 33.305",
             "Sector List",
             "3 Kelvin van der Linde Schubert Motorsport theoretical best time: 1:19.957",
             "1 0 1:33.202 42.700 18.574 31.928 130 186 3 0 1:20.698 42.031 17.579 21.088 168 225",
             "2 0 1:55.162 56.338 212 28.732 151 30.092 206 4 0 1:20.818 42.050 170 225"]
    laps = adac.parse(lines)
    assert [(lp.lap, lp.time_s, lp.pit) for lp in laps] == [(1, 93.202, False), (2, 115.162, True), (3, 80.698, False), (4, 80.818, False)]
    assert laps[0].sectors == [42.7, 18.574, 31.928] and laps[1].sectors == [56.338, 28.732, 30.092]
    assert laps[3].sectors is None                      # only one of three was recorded
    assert laps[3].elapsed_s == 369.88


def test_adac_grid_pole_side():

    def w(text, x, top):
        return {"text": text, "x0": x, "x1": x + 5 * len(text), "top": top}
    words = [w("POLE", 353, 100)]
    for i, (left, right) in enumerate((("91", "11"), ("3", "48"), ("2", "14"), ("8", "80")), 1):
        words += [w(left, 58, 100 + 30 * i), w(str(i), 287, 100 + 30 * i), w(right, 366, 100 + 30 * i)]
    assert list(adac.grid([words])) == ["11", "91", "48", "3", "14", "2", "80", "8"]


def test_a_penalty_does_not_hide_the_race():
    results = [res(i + 1, str(i), f"D {i}") for i in range(20)]
    moved = [match.Row(number=str(i)) for i in [19, *range(19)]]             # last car first on the road
    assert match.score(results, moved) > 0.85
    other = [match.Row(number=str(i)) for i in [3, 0, 7, 1, 12, 5, 2, 9, 4, 16, 6, 11, 8, 19, 10, 14, 13, 18, 15, 17]]
    assert match.score(results, other) < 0.5


def test_speedsport_grid():
    car = '<tr><td><span class="x__nr">#{0}</span><a href="/drivers/d-{0}">D</a></td></tr>'
    page = "<table><th>Finishers</th>" + "".join(car.format(n) for n in (7, 3, 5)) + "</table>" \
        "<table><th>Starting grid</th>" + "".join(car.format(n) for n in (3, 5, 7)) + "</table>"
    assert [(r.number, r.driver, r.grid) for r in sources.speedsport_rows(page)] == [("7", "d-7", 3), ("3", "d-3", 1), ("5", "d-5", 2)]


def test_7_and_007_are_two_cars():
    assert match.same_cars(["7", "007", "12", "3"], ["007", "7", "012", "03"]) == {"7": "7", "007": "007", "12": "012", "3": "03"}
    results = [res(1, "7", "A B"), res(2, "007", "C D")]
    rows = [match.Row(number="007", laps=9), match.Row(number="7", laps=10)]
    link = match.pair(results, rows)
    assert [link[id(r)].laps for r in results] == [10, 9]


@pytest.mark.parametrize("text,seconds", [("48:20:764", 2900.764), ("39:09:2815", 2349.2815), ("+1:349", 1.349), ("30.01.599", 1801.599),
                                          ("1:01:35.627", 3695.627), ("+1:07.087", 67.087), ("+0.439", 0.439)])
def test_mistyped_clocks(text, seconds):
    assert sources.clock(text) == pytest.approx(seconds)


def test_a_race_time_that_cannot_be():
    rows = [match.Row(number="1", pos=1, laps=12, time_s=84512.0), match.Row(number="2", pos=2, laps=12, time_s=84512.3),
            match.Row(number="3", pos=3, laps=12, time_s=84512.0 + 921)]
    lead = match.leader(rows)
    assert lead is rows[0] and lead.time_s == pytest.approx(1408.533, abs=0.01)
    assert rows[1].time_s - lead.time_s == pytest.approx(0.3) and rows[2].time_s is None


def test_a_lapped_car_does_not_lead():
    rows = [match.Row(number="7", pos=1, laps=10, time_s=1158.8), match.Row(number="5", pos=12, laps=10, time_s=1051.9)]
    assert match.leader(rows) is rows[0] and rows[1].laps == 9 and rows[1].time_s is None
