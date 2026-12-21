from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from billy.reminders import (
    ReminderError, is_clock_question, is_list, is_set_clock, parse_cancel, parse_reminder, server_clock,
)
from billy.store import Store

WINTER = 1_800_000_000.0  # 2027-01-15 08:00:00 UTC = 08:00:00 London (GMT)
SUMMER = 1_783_000_000.0  # 2026-07-02 13:46:40 UTC = 14:46:40 London (BST, UTC+1)


@pytest.mark.parametrize(
    "msg, seconds, what",
    [
        ("remind me in 20 minutes to send an attack", 1200, "send an attack"),
        ("remind me to send an attack in 20 min", 1200, "send an attack"),
        ("remind me in 1h 30m to check the farms", 5400, "check the farms"),
        ("remind me in 1 hour and 5 minutes: celebration", 3900, "celebration"),
        ("remind me in 90 seconds about the hero", 90, "the hero"),
        ("remind me in half an hour to feed the troops", 1800, "feed the troops"),
        ("remind me in an hour that the palace is done", 3600, "the palace is done"),
        ("remind me in 1.5 hours to wake up", 5400, "wake up"),
    ],
)
def test_relative(msg, seconds, what):
    r = parse_reminder(msg, WINTER)
    assert r.due_ts == WINTER + seconds
    assert r.text == what
    assert r.targets == []


def test_mentions():
    r = parse_reminder("remind <@123> and <@!456> in 10 min to send chiefs", WINTER)
    assert r.targets == [123, 456]
    assert r.text == "send chiefs"


def test_server_clock_is_london():
    assert server_clock(WINTER) == "08:00:00"
    assert server_clock(SUMMER) == "14:46:40"


@pytest.mark.parametrize(
    "msg",
    ["remind me 13:30 to send next attack", "remind me at 13:30 to send next attack",
     "remind me to send next attack at 13:30", "remind me 13:30:00 to send next attack"],
)
def test_absolute_winter(msg):
    r = parse_reminder(msg, WINTER)  # London 08:00:00 -> 13:30:00 is 5.5 h later
    assert r.due_ts == WINTER + 5.5 * 3600
    assert r.server_clock == "13:30:00"
    assert r.text == "send next attack"


def test_absolute_summer_time():
    r = parse_reminder("remind me 15:00 to x", SUMMER)  # London 14:46:40 BST
    assert r.due_ts == SUMMER + 800
    assert server_clock(r.due_ts) == "15:00:00"


def test_absolute_with_seconds():
    r = parse_reminder("remind me 15:58:30 send def", SUMMER)
    assert server_clock(r.due_ts) == "15:58:30"


def test_absolute_earlier_means_tomorrow():
    r = parse_reminder("remind me 06:30 to x", WINTER)  # London 08:00 now: 06:30 was 1.5 h ago -> tomorrow
    assert r.due_ts == WINTER - 90 * 60 + 86400


def test_absolute_just_passed_asks():
    with pytest.raises(ReminderError, match="was 30 min ago. Did you mean the one tomorrow"):
        parse_reminder("remind me 07:30 to x", WINTER)  # London 08:00 now
    r = parse_reminder("remind me tomorrow 07:30 to x", WINTER)
    assert r.due_ts == WINTER - 30 * 60 + 86400


@pytest.mark.parametrize("msg", ["remind me to send", "remind me in 0 minutes x", "remind me in 9 days to x",
                                 "remind me in 5 min and 10:00:00 x", "remind me 25:00 x"])
def test_bad(msg):
    with pytest.raises(ReminderError):
        parse_reminder(msg, WINTER)


def test_small_commands():
    assert parse_cancel("cancel 3") == 3
    assert parse_cancel("cancel reminder #12") == 12
    assert parse_cancel("cancel everything") is None
    assert is_list("reminders") and is_list("my reminders") and is_list("list reminders")
    assert is_clock_question("what time is it?") and is_clock_question("server time")
    assert not is_clock_question("server time is 10:00:00")
    assert is_set_clock("server time is 10:00:00")


def test_store_roundtrip():
    s = Store(":memory:")
    rid = s.add_reminder(1, 2, 3, [3, 4], WINTER + 10, "hi")
    assert s.due_reminders(WINTER) == []
    due = s.due_reminders(WINTER + 10)
    assert [r.id for r in due] == [rid] and due[0].targets == [3, 4]
    assert s.cancel(1, rid)
    assert s.pending(1) == []


def _at(*a):
    return datetime(*a, tzinfo=ZoneInfo("Europe/London")).timestamp()


def test_after_midnight_offsets_use_last_nights_clock():
    now = _at(2026, 12, 3, 0, 2)
    for msg in ["remind me 10 min after 23:55:00 x", "remind me 23:55:00 plus 10 min x"]:
        assert parse_reminder(msg, now).due_ts == pytest.approx(_at(2026, 12, 3, 0, 5), abs=1)


def test_just_passed_asks_also_across_midnight_and_for_tonight_and_leads():
    with pytest.raises(ReminderError, match="40 min ago. Did you mean the one today"):
        parse_reminder("remind me at 23:50 x", _at(2026, 12, 3, 0, 30))
    with pytest.raises(ReminderError, match="30 min ago"):
        parse_reminder("remind me tonight at 22:00 x", _at(2026, 12, 2, 22, 30))
    with pytest.raises(ReminderError, match="19 s ago"):
        parse_reminder("remind me 2 min before 15:58:51 x", _at(2026, 12, 2, 15, 59, 10))
    # long gone: the next one
    assert parse_reminder("remind me tonight at 01:00 x", _at(2026, 12, 2, 23, 0)).due_ts == pytest.approx(_at(2026, 12, 3, 1, 0), abs=1)


def test_clock_change_sundays_only_matter_for_that_night():
    assert parse_reminder("remind me tomorrow 01:30:00 x", _at(2026, 10, 25, 12, 0)).due_ts == pytest.approx(_at(2026, 10, 26, 1, 30), abs=1)
    assert parse_reminder("remind me 2 min before 01:15:00 x", _at(2027, 3, 28, 12, 0)).due_ts == pytest.approx(_at(2027, 3, 29, 1, 13), abs=1)
    with pytest.raises(ReminderError, match="doesn't exist on Sun 28 Mar.*in 2h 30m"):
        parse_reminder("remind me at 01:30:00 x", _at(2027, 3, 27, 22, 0))


def test_old_databases_migrate(tmp_path):
    import sqlite3

    from billy.store import MIGRATIONS

    path = tmp_path / "v2.db"
    db = sqlite3.connect(str(path))  # a database as the previous release left it
    for i, sql in enumerate(MIGRATIONS[:2]):
        db.executescript(f"BEGIN; {sql}; PRAGMA user_version = {i + 1}; COMMIT;")
    db.execute("INSERT INTO reminders (guild_id, channel_id, author_id, targets, due_ts, text, created_ts) "
               "VALUES (9, 5, 1, '1', 100.0, 'x', 0)")
    db.commit()
    db.close()
    rid = 1
    s = Store(str(path))
    assert s.version == len(MIGRATIONS) and s.get(9, rid).text == "x" and s.get(9, rid).first_fail_ts is None
    s.save_answer(1, 5, [2, 3], [rid], "billy x")
    assert s.get_answer(1).reply_ids == [2, 3]
    assert sqlite3.connect(str(path)).execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)


def test_version_3_databases_get_the_settings_table(tmp_path):
    import sqlite3

    from billy.store import MIGRATIONS

    path = tmp_path / "v3.db"
    db = sqlite3.connect(str(path))  # as the release before the restart catch-up left it
    for i, sql in enumerate(MIGRATIONS[:3]):
        db.executescript(f"BEGIN; {sql}; PRAGMA user_version = {i + 1}; COMMIT;")
    db.execute("INSERT INTO answers (message_id, channel_id, reply_ids, reminder_ids, content, created_ts) "
               "VALUES (1, 5, '2', '', 'billy x', 0)")
    db.commit()
    db.close()
    s = Store(str(path))
    assert s.version == len(MIGRATIONS) and s.get_answer(1).reply_ids == [2]
    assert s.get_meta("last_alive") is None and s.get_meta("x", "d") == "d"
    s.set_meta("last_alive", "123.5")
    s.set_meta("last_alive", "124.5")  # replaces
    assert Store(str(path)).get_meta("last_alive") == "124.5"
    assert s.del_meta("last_alive") and not s.del_meta("last_alive") and s.get_meta("last_alive") is None


def test_live_plans_are_the_ones_with_a_send_still_to_come():
    from billy.store import PlanRow

    s = Store(":memory:")
    s.add_plan(9, 5, 101, 1, [PlanRow(100.0, "x"), PlanRow(300.0, "y")])
    s.add_plan(9, 5, 102, 1, [PlanRow(150.0, "z")])
    assert [p.message_id for p in s.live_plans(120.0)] == [101, 102]
    assert [p.message_id for p in s.live_plans(200.0)] == [101]
    assert s.live_plans(300.0) == []


def test_open_answers_are_the_ones_with_a_send_or_a_reminder_to_come():
    from billy.store import PlanRow

    s = Store(":memory:")
    s.add_plan(9, 5, 201, 1, [PlanRow(300.0, "x")])  # Billy's answer 201 has a send at 300
    s.save_answer(101, 5, [201], [], "billy land ...")
    s.save_answer(102, 5, [202], [s.add_reminder(9, 5, 1, [1], 500.0, "def")], "billy remind me ...")
    s.save_answer(103, 5, [203], [s.add_reminder(9, 5, 1, [1], 500.0, "old")], "billy remind me ...")
    s.cancel(9, 2)
    s.save_answer(104, 5, [204], [], "billy ping")
    assert [a.message_id for a in s.open_answers(100.0)] == [101, 102]
    assert [a.message_id for a in s.open_answers(400.0)] == [102]  # the send has passed
