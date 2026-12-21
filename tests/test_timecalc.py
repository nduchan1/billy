"""Real cases from the Travian nerd log (several confirmed in game)."""

import pytest

from billy.timecalc import CalcError, follow_home_send, landing_time, parse_duration, send_time


@pytest.mark.parametrize(
    "landing, travel, expected",
    [
        ("20:19:59", "0:44:43", "19:35:16"),  # 2026-11-14
        ("20:20:00", "0:13:50", "20:06:10"),  # 2026-11-14 palace build start
        ("19:04:59", "3:06:08", "15:58:51"),  # 2026-11-15, confirmed in game
        ("23:50:00", "1:04:14", "22:45:46"),  # 2026-11-29
        ("23:50:01", "0:31:37", "23:18:24"),  # 2026-11-30
        ("23:50:01", "0:23:05", "23:26:56"),
        ("23:50:01", "0:20:00", "23:30:01"),
        ("23:50:02", "0:13:50", "23:36:12"),  # palace build
        ("19:05:00", "2:45:58", "16:19:02"),  # op table 2026-11-15
        ("19:05:00", "2:24:13", "16:40:47"),
        ("19:05:00", "2:22:45", "16:42:15"),
        ("19:05:00", "2:16:16", "16:48:44"),
        ("19:05:00", "2:15:52", "16:49:08"),
        ("19:05:00", "1:51:54", "17:13:06"),
    ],
)
def test_send_time_real_cases(landing, travel, expected):
    r = send_time(landing, travel)
    assert str(r) == expected
    assert r.day_offset == 0


def test_follow_home_real_case():
    # 2026-11-27: hit at 16:41:06, his return 9:05, my travel 7:29
    home, send = follow_home_send("16:41:06", "9:05", "7:29")
    assert str(home) == "16:50:11"
    assert str(send) == "16:42:42"


def test_crosses_midnight():
    r = send_time("00:10:00", "0:20:00")
    assert str(r) == "23:50:00"
    assert r.day_offset == -1
    assert r.day_note() == "the day before"


def test_long_travel_over_a_day():
    r = send_time("12:00:00", "25:00:01")
    assert str(r) == "10:59:59"
    assert r.day_offset == -1  # 13:00:01 before midnight -> the day before
    r2 = send_time("12:00:00", "36:00:01")
    assert str(r2) == "23:59:59"
    assert r2.day_offset == -2


def test_durations():
    assert parse_duration("0:44:43") == 2683
    assert parse_duration("9:05") == 545
    assert parse_duration("27:00:00") == 97200


@pytest.mark.parametrize("bad", ["20:19", "24:00:00", "12:60:00", "abc", "20:19:5"])
def test_rejects_bad_clock(bad):
    with pytest.raises(CalcError):
        send_time(bad, "0:10:00")


@pytest.mark.parametrize(
    "landing, travel, sent",
    [
        ("20:19:59", "0:44:43", "19:35:16"),
        ("19:04:59", "3:06:08", "15:58:51"),  # confirmed in game
        ("23:50:01", "0:31:37", "23:18:24"),
        ("19:05:00", "2:45:58", "16:19:02"),
    ],
)
def test_landing_time_is_the_exact_reverse(landing, travel, sent):
    r = landing_time(sent, travel)
    assert str(r) == landing
    assert r.day_offset == 0


def test_landing_time_crosses_midnight():
    r = landing_time("23:30:00", "0:31:37")
    assert str(r) == "00:01:37"
    assert r.day_offset == 1
    assert r.day_note() == "the next day"
    r2 = landing_time("12:00:00", "36:00:00")
    assert str(r2) == "00:00:00" and r2.day_offset == 2
