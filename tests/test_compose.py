"""Answers placed in real time: clock-change nights, countdowns, same-second order, send plans."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from billy import clock
from billy.reply import answer, compose
from billy.understand import understand

L = ZoneInfo("Europe/London")


def ts(*a):
    return datetime(*a, tzinfo=L).timestamp()


def test_spring_clock_change_send_is_real_time():
    # Sun 28 Mar 2027: 01:00 GMT -> 02:00 BST. Landing 03:30 BST with 3 h travel = sent 23:30 GMT the evening before.
    now = ts(2027, 3, 27, 22, 0)
    out = compose(understand("land 03:30:00 tt 3:00:00"), now).text
    assert "**23:30:00 (the day before)**" in out and "clocks change" in out
    assert answer(understand("land 03:30:00 tt 3:00:00")).count("00:30:00") == 1  # plain maths without `now`


def test_autumn_clock_change_send_is_real_time():
    # Sun 25 Oct 2026: 02:00 BST -> 01:00 GMT. Landing 03:00 GMT with 3 h travel = sent 01:00 BST (real time).
    now = ts(2026, 10, 24, 22, 0)
    out = compose(understand("land 03:00:00 tt 3:00:00"), now).text
    assert "**01:00:00 (1st, before the clocks go back)**" in out and "clocks change" in out


def test_forward_across_the_change():
    now = ts(2027, 3, 27, 23, 0)
    out = compose(understand("sent at 23:30:00, travel 3:00:00"), now).text
    assert "**03:30:00 (the next day)**" in out


def test_skipped_clock_reading_asks():
    now = ts(2027, 3, 27, 22, 0)
    with pytest.raises(clock.ClockError, match="jump forward"):
        compose(understand("land 01:30:00 tt 0:30:00"), now)


def test_normal_days_match_plain_maths():
    now = ts(2026, 12, 2, 15, 46, 17)
    for msg in ["land 19:04:59 tt 3:06:08", "land 00:10:00 tt 0:20:00", "sent at 23:58:51, travel 3:06:08",
                "follow home: he hits 16:41:06, return 9:05, my travel 7:29", "land 12:00:00, takes 25:00:01"]:
        pure = answer(understand(msg)).splitlines()[1]
        assert compose(understand(msg), now).text.splitlines()[1] == pure, msg


def test_countdown_and_passed_warning():
    now = ts(2026, 12, 2, 15, 46, 17)
    assert "⏳ in 12 min 34 s" in compose(understand("land 19:04:59 tt 3:06:08"), now).text
    out = compose(understand("land 15:50:00 tt 0:10:00"), now)
    assert "⚠️ that was 6 min 17 s ago" in out.text and out.rows == []


def test_same_second_rows_keep_the_given_order():
    out = compose(understand("land 03:00:00 nuke 1:00:00, chiefs 1:00:00, chief2 1:00:00"), ts(2026, 12, 2, 12, 0))
    rows = [line for line in out.text.splitlines() if line.startswith("• ")]
    assert ["nuke" in rows[0], "chiefs" in rows[1], "chief2" in rows[2]] == [True, True, True]
    assert "top to bottom" in out.text
    assert [r.label for r in out.rows] == ["nuke", "chiefs", "chief2"]


def test_same_label_keeps_troop_words():
    out = answer(understand("land 03:00:00 nuke from A12 1:00:00, chiefs from A12 1:00:00"))
    assert "nuke A12" in out and "chiefs A12" in out


def test_plan_rows_have_real_times():
    now = ts(2026, 12, 2, 15, 46, 17)
    out = compose(understand("land 19:04:59 <@7> 3:06:08, A12 2:10:15"), now)
    assert [r.send_clock for r in out.rows] == ["15:58:51", "16:54:44"]
    assert out.rows[0].user_id == 7 and out.rows[0].send_ts == pytest.approx(ts(2026, 12, 2, 15, 58, 51))
    assert out.rows[1].detail == "lands 19:04:59 • travel 2:10:15"


def test_forward_answers_have_no_plan():
    assert compose(understand("sent at 15:58:51, travel 3:06:08"), ts(2026, 12, 2, 15, 0)).rows == []


def test_follow_home_after_his_hit_is_today():
    # he hit 2 h ago; his troops get home at 19:00, so I send at 17:00 today (not tomorrow)
    now = ts(2026, 12, 2, 16, 0)
    for msg in ["follow home: he hits 14:00:00, return 5:00:00, my travel 2:00:00", "14:00:00 5:00:00 2:00:00 follow"]:
        out = compose(understand(msg), now)
        assert "**17:00:00**" in out.text and "⏳ in 1 h 0 min" in out.text, msg
        assert out.rows[0].send_ts == pytest.approx(ts(2026, 12, 2, 17, 0))


def test_sent_in_the_past_tense_is_the_last_one():
    now = ts(2026, 12, 2, 15, 0)
    assert "⏳ in 1 h 0 min" in compose(understand("sent at 02:00:00, travel 14:00:00"), now).text
    assert "landed 10 h 0 min ago" in compose(understand("sent at 02:00:00, travel 3:00:00"), now).text
    # not past tense: the nearest one
    assert "⏳ in 14 h 0 min" in compose(understand("send at 02:00:00 travel 3:00:00, when does it land?"), now).text


def test_a_skipped_or_doubled_reading_outside_the_window_is_no_problem():
    # Sun 28 Mar 2027 after the jump: Monday's 01:00:30 is meant (Sunday's never existed and is past anyway)
    out = compose(understand("land 01:00:30 tt 0:20:00"), ts(2027, 3, 28, 3, 15))
    assert "**00:40:30**" in out.text and "⏳ in 21 h 25 min" in out.text
    # Sat 24 Oct 01:15: today's 01:00:30 (15 min ago); Sunday's doubled one isn't in the window
    assert "that was 34 min 30 s ago" in compose(understand("land 01:00:30 tt 0:20:00"), ts(2026, 10, 24, 1, 15)).text
    # but a doubled reading that is the one meant still asks
    with pytest.raises(clock.ClockError, match="happens twice"):
        compose(understand("land 01:30:00 tt 0:20:00"), ts(2026, 10, 24, 22, 0))


def test_no_alarm_hint_without_reminders():
    out = compose(understand("land 23:59:59 tt 0:30:00"), ts(2026, 12, 2, 12, 0), hint=False)
    assert "React ⏰" not in out.text and out.rows
