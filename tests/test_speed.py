from billy import speed

# The in-game travel simulator on the group's 3x server (user's screenshots, 2026-12-06):
# (50|-52) -> (-147|-33), distance 197.91. Speed 8 (rams) TS 1: 21:01:58. Speed 6 (catapults) TS 3: 21:51:58.
D = speed.distance(50, -52, -147, -33)
RAM_TS1 = 21 * 3600 + 1 * 60 + 58
CATA_TS3 = 21 * 3600 + 51 * 60 + 58


def test_distance_matches_the_game():
    assert f"{D:.2f}" == "197.91"


def test_distance_wraps_around_the_map():
    assert speed.distance(195, 0, -195, 0) == 11  # 195 -> 200 -> -200 -> -195
    assert speed.distance(0, -200, 0, 200) == 1


def test_travel_matches_the_simulator_to_the_second():
    assert round(speed.travel(D, 4, ts=1)) == RAM_TS1
    assert round(speed.travel(D, 3, ts=3)) == CATA_TS3


def test_close_range_ignores_the_tournament_square():
    assert speed.travel(15, 3, ts=0) == speed.travel(15, 3, ts=20)


def test_catapults_and_rams_told_apart_with_an_8_minute_window():
    # sent somewhere in an 8-minute window: the travel time is known within 8 minutes
    f = speed.fits(D, CATA_TS3 - 240, CATA_TS3 + 240)
    speeds = {x.speed for x in f}
    assert 3 in speeds and 4 not in {x.speed for x in f if 1 in x.levels}  # not rams at TS 1
    cata = next(x for x in f if x.speed == 3)
    assert 3 in cata.levels


def test_known_ts_level_settles_it():
    f = speed.fits(D, RAM_TS1 - 240, RAM_TS1 + 240, levels=(1,))
    assert [x.speed for x in f] == [4]


def test_artefact_only_when_nothing_else_fits():
    # a ram with a x2 speed artefact at TS 0, known to the second: no plain speed and TS level gives that
    t = speed.travel(D, 4, ts=0, artefact=2.0)
    assert speed.fits(D, t - 1, t + 1) == [speed.Fit(4, (0,), 2.0)]
    # a plain fit wins over an artefact one
    t = speed.travel(D, 3, ts=5)
    assert speed.fits(D, t - 300, t + 300) == [speed.Fit(3, (5,))]
    t = speed.travel(D, 4, ts=2)
    assert speed.fits(D, t - 300, t + 300) == [speed.Fit(4, (2,))]
    assert speed.fits(D, 1, 2) == []  # impossible: no speed is that fast


def test_describe():
    text = speed.describe([speed.Fit(3, (2, 3, 4)), speed.Fit(4, (0,))], D)
    assert text == "**catapults** (TS 2–4) or **rams/chief** (TS 0)"
    assert speed.describe([speed.Fit(3, tuple(range(21)))], D) == "**catapults** (any TS)"
    assert speed.describe([speed.Fit(5, (1, 3, 4))], D) == "**chief (Gaul/Hun)/settlers** (TS 1, 3–4)"
    assert "artefact" in speed.describe([speed.Fit(3, (0,), 1.5)], D)
    assert speed.describe([], D).startswith("no unit")


def test_likely_levels():
    assert speed.likely_levels([(1, 2, 3), (2, 3, 4)]) == (2, 3)
    assert speed.likely_levels([(1,), (5,)]) is None
    assert speed.likely_levels([]) is None
