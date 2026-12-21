"""The database: migration 6 (who each AI call was for, how long it took, per-player limits), migration 7 (answers
to bring up to date) and what reads them."""

import sqlite3

from billy.store import MIGRATIONS, Store


def test_version_5_databases_get_user_ids_durations_and_limits(tmp_path):
    path = tmp_path / "v5.db"
    db = sqlite3.connect(str(path))  # as the first AI release left it
    for i, sql in enumerate(MIGRATIONS[:5]):
        db.executescript(f"BEGIN; {sql}; PRAGMA user_version = {i + 1}; COMMIT;")
    db.execute("INSERT INTO ai_usage (ts, model, purpose, cost_usd, ok) VALUES (100.0, 'm', 'chat', 0.5, 1)")
    db.commit()
    db.close()
    s = Store(str(path))
    assert s.version == len(MIGRATIONS) >= 6
    assert s.ai_spend(0) == (0.5, 1)  # the old rows are kept; they have no user and no duration
    assert s.db.execute("SELECT user_id, duration_ms FROM ai_usage").fetchone() == (None, None)
    s.add_ai_usage(200.0, "m", "check", 1, 2, 0, 0, 0.25, True, None, 7, user_id=42, duration_ms=1234)
    assert s.db.execute("SELECT user_id, duration_ms, message_id FROM ai_usage WHERE ts = 200").fetchone() == (42, 1234, 7)
    assert s.take_limit(42, "chat", 1, 600, 300.0)
    assert sqlite3.connect(str(path)).execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)


def test_version_6_databases_keep_their_answers_and_can_mark_one_to_be_redone(tmp_path):
    """Migration 7: the answers Billy recorded before are kept as done; one marked to be redone (an update that
    failed or was cut off) is among the open answers the catch-up looks at, whatever its plan or reminders."""
    path = tmp_path / "v6.db"
    db = sqlite3.connect(str(path))  # as the search release left it
    for i, sql in enumerate(MIGRATIONS[:6]):
        db.executescript(f"BEGIN; {sql}; PRAGMA user_version = {i + 1}; COMMIT;")
    db.execute("INSERT INTO answers (message_id, channel_id, reply_ids, reminder_ids, content, created_ts) "
               "VALUES (1, 5, '2 3', '', 'billy what is a cata?', 0)")
    db.commit()
    db.close()
    s = Store(str(path))
    assert s.version == len(MIGRATIONS) == 7
    old = s.get_answer(1)
    assert (old.reply_ids, old.content, old.redo) == ([2, 3], "billy what is a cata?", False)
    assert s.open_answers(0.0) == []  # no plan, no reminder, nothing to redo
    s.save_answer(1, 5, [2, 3], [], "billy what is a cata?", redo=True)
    assert [(a.message_id, a.redo) for a in s.open_answers(0.0)] == [(1, True)]
    s.save_answer(1, 5, [2], [], "billy what is a trebuchet?")  # brought up to date: done again
    assert s.get_answer(1).redo is False and s.open_answers(0.0) == []


def test_a_limit_counts_uses_in_the_window_and_survives_a_restart(tmp_path):
    path = str(tmp_path / "b.db")
    s = Store(path)
    assert s.take_limit(1, "chat", 2, 600, 1000.0)
    assert s.take_limit(1, "chat", 2, 600, 1100.0)
    assert not s.take_limit(1, "chat", 2, 600, 1200.0)  # two in the last 10 min
    assert s.take_limit(2, "chat", 2, 600, 1200.0)  # someone else
    assert s.take_limit(1, "history", 2, 600, 1200.0)  # another kind
    again = Store(path)  # a restart (or an update) doesn't reset it
    assert not again.take_limit(1, "chat", 2, 600, 1599.0)
    assert again.take_limit(1, "chat", 2, 600, 1600.0)  # the first one is exactly 10 min old: out of the window
    assert not again.take_limit(1, "chat", 2, 600, 1600.0)


def test_a_refused_use_is_not_recorded():
    s = Store(":memory:")
    assert s.take_limit(1, "search", 1, 60, 0.0)
    for t in range(1, 60):
        assert not s.take_limit(1, "search", 1, 60, float(t))
    assert s.take_limit(1, "search", 1, 60, 60.0)  # the refused ones didn't count


def test_a_use_given_back_no_longer_counts():
    s = Store(":memory:")
    assert s.take_limit(1, "search", 2, 600, 100.0) and s.take_limit(1, "search", 2, 600, 200.0)
    assert not s.take_limit(1, "search", 2, 600, 300.0)
    s.give_back(1, "search", 200.0)  # one use, of that player, kind and moment
    s.give_back(1, "search", 999.0)  # none made then: nothing changes
    s.give_back(2, "search", 100.0)
    s.give_back(1, "chat", 100.0)
    assert s.db.execute("SELECT user_id, kind, ts FROM user_limits").fetchall() == [(1, "search", 100.0)]
    assert s.take_limit(1, "search", 2, 600, 300.0)


def test_old_limit_records_are_pruned():
    s = Store(":memory:")
    s.take_limit(1, "chat", 5, 600, 0.0)
    s.take_limit(1, "chat", 5, 600, 90_000.0)
    s.prune(now_ts=90_000.0)
    assert s.db.execute("SELECT ts FROM user_limits").fetchall() == [(90_000.0,)]


def test_durations_of_the_timed_calls_that_worked():
    """`billy ai` says how long timing checks take: the calls for those purposes with a usable answer that were
    timed, in the order they were made."""
    s = Store(":memory:")
    s.add_ai_usage(100.0, "m", "check", 0, 0, 0, 0, 0.0, True, duration_ms=4000)
    s.add_ai_usage(101.0, "m", "rescue", 0, 0, 0, 0, 0.0, True, duration_ms=900)
    s.add_ai_usage(102.0, "m", "check", 0, 0, 0, 0, 0.0, False, "cancelled: deadline", duration_ms=45000)  # failed
    s.add_ai_usage(103.0, "m", "chat", 0, 0, 0, 0, 0.0, True, duration_ms=3000)  # another purpose
    s.add_ai_usage(104.0, "m", "check", 0, 0, 0, 0, 0.0, True)  # from before durations were recorded
    s.add_ai_usage(50.0, "m", "check", 0, 0, 0, 0, 0.0, True, duration_ms=7000)  # before the moment asked about
    assert s.ai_durations(100.0, ("check", "rescue")) == [4000, 900]
    assert s.ai_durations(0.0, ("check",)) == [4000, 7000]
    assert s.ai_durations(0.0, ()) == []
