"""Routing, reminders end to end, send-time reminders, and the help examples (no Discord needed)."""

import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from billy.reminders import ReminderError, parse_reminder
from billy.router import HELP_TEXT, MAX_INPUT, Ctx, plan_lead, route
from billy.store import Store

L = ZoneInfo("Europe/London")
NOW = datetime(2026, 12, 2, 15, 46, 17, tzinfo=L).timestamp()


def ctx(store=None, author=1, guild=9, **kw):
    return Ctx(now=kw.pop("now", NOW), author_id=author, author_name="Ann", guild_id=guild, channel_id=5,
               message_id=100, store=store or Store(":memory:"), latency_ms=42, **kw)


def test_ping_only_when_it_is_just_ping():
    assert route("ping", ctx()).route == "ping"
    r = route("ping me in 20 minutes to send def", ctx())  # used to answer "Pong!" and set nothing
    assert r.route == "reminder" and r.reminder_ids


@pytest.mark.parametrize("msg, want", [("reminders", "list"), ("reminder list", "list"), ("my reminders", "list"),
                                       ("cancel 3", "cancel"), ("time", "clock"), ("status", "status"), ("help", "help")])
def test_commands(msg, want):
    assert route(msg, ctx()).route == want


def test_reminders_need_a_server_channel():
    r = route("remind me in 10 min to send def", ctx(guild=None))
    assert r.kind == "asks" and "not in DMs" in r.text


def test_remind_us_asks_who():
    r = route("remind us at 02:50 op starts", ctx())
    assert r.kind == "asks" and "mention them" in r.text


def test_remind_mentions_and_me():
    s = Store(":memory:")
    r = route("remind <@2> and me in 10 min to send chiefs", ctx(s))
    assert "<@2> and you" in r.text
    assert s.pending(9)[0].targets == [2, 1]
    route("remind <@2> in 10 min to x", ctx(s))
    assert s.pending(9)[1].targets == [2]


def test_cancel_says_what_was_cancelled():
    s = Store(":memory:")
    route("remind <@2> in 10 min to send chiefs", ctx(s))
    r = route("cancel 1", ctx(s, author=3))
    assert "send chiefs" in r.text and "<@2>" in r.text and "set by <@1>" in r.text
    assert route("cancel 1", ctx(s)).kind == "asks"


def test_reminder_lead_already_passed_pings_right_away():
    s = Store(":memory:")
    now = datetime(2026, 12, 3, 2, 59, 0, tzinfo=L).timestamp()
    r = route("remind me 2 min before 03:00:30 to send def", ctx(s, now=now))
    assert "ping right away" in r.text
    assert s.pending(9)[0].due_ts - now < 5  # not tomorrow


def test_too_long():
    assert route("land 19:04:59 " + "x" * MAX_INPUT, ctx()).route == "too_long"


def test_timing_answer_carries_a_plan():
    r = route("land 23:59:59 <@2> 0:30:00, A12 0:20:00", ctx())
    assert r.route == "timing" and [p.label for p in r.plan] == ["<@2>", "A12"]
    assert r.plan[0].user_id == 2 and r.plan[1].user_id is None
    assert "React ⏰" in r.text


def test_reply_to_a_plan_with_a_lead():
    s = Store(":memory:")
    r = route("land 23:59:59 tt 0:30:00", ctx(s))
    s.add_plan(9, 5, 555, 1, r.plan)
    plan = s.plan_by_message(555)
    out = route("remind me 5 min before", ctx(s, author=4, reply_plan=plan))
    assert out.route == "plan_reminder" and "5 min before" in out.text
    rem = s.pending(9)[0]
    assert rem.targets == [4] and rem.due_ts == pytest.approx(rem.anchor_ts - 300, abs=1)
    # a normal reminder in a reply still works as a normal reminder
    assert route("remind me at 20:00 to eat", ctx(s, reply_plan=plan)).route == "reminder"


@pytest.mark.parametrize("text, lead", [("remind me", 120), ("remind me 5 min before", 300), ("remind me 30 sec before", 30),
                                        ("ping me a minute before", 60), ("remind me 1h 30m before each", 5400)])
def test_plan_lead(text, lead):
    assert plan_lead(text)[0] == lead


def test_plan_lead_is_not_a_normal_reminder():
    assert plan_lead("remind me at 20:00 to eat") is None
    assert plan_lead("remind me in 10 min") is None


def test_every_help_example_works():
    s = Store(":memory:")
    examples = re.findall(r"`(billy [^`]+)`", HELP_TEXT)
    assert len(examples) > 10
    for ex in examples:
        text = re.sub(r"^billy\s+", "", ex).replace("@Kvis", "<@2>").replace("@Pelle", "<@3>")
        r = route(text, ctx(s))
        if "remind me 5 min before" in ex:  # only meaningful as a reply to a send plan
            continue
        assert r.kind == "answer", (ex, r.text)


def test_regex_safety_long_inputs_are_fast():
    t = time.time()
    parse_reminder("remind me in " + "5m  " * 200 + "to send def", NOW)
    route("land 19:04:59 " + "approx " * 250, ctx())
    route(" ".join(["send at"] * 200) + " 19:04:59 3:06:08", ctx())
    route("remind me " + "1 min before " * 100 + "15:58:51", ctx())
    route("send at " + "approx" * 290 + " x 19:04:59 3:06:08", ctx())  # glued filler words
    assert time.time() - t < 2


def test_reminder_who_and_text_limits():
    with pytest.raises(ReminderError, match="too long"):
        parse_reminder("remind me in 10 min to " + "x" * 1600, NOW)


@pytest.mark.parametrize("text, lead", [
    ("remind me 5 min before to send", 300), ("remind me 5 min before each send", 300), ("remind me 5 min before pls", 300),
    ("remind me 5 min before, thanks", 300), ("remind me 5 min before!!", 300), ("remind me one minute before", 60),
    ("remind me 5 min b4", 300), ("remind me 5 min prior", 300), ("set a reminder 5 min before", 300),
    ("remind me before each send", 120), ("remind me 2 minutes before each of them", 120),
])
def test_plan_lead_natural_phrasings(text, lead):
    assert plan_lead(text)[0] == lead


@pytest.mark.parametrize("text", ["remind them", "remind all", "ping all", "alert them", "remind every", "remind everyone"])
def test_plan_reply_to_a_group_asks_who(text):
    s = Store(":memory:")
    r = route("land 23:59:59 tt 0:30:00", ctx(s))
    s.add_plan(9, 5, 555, 1, r.plan)
    out = route(text, ctx(s, author=4, reply_plan=s.plan_by_message(555)))
    assert out.kind == "asks" and "mention them" in out.text and s.pending(9) == []


def test_a_plan_reply_billy_cant_read_explains_the_plan_form():
    s = Store(":memory:")
    r = route("land 23:59:59 tt 0:30:00", ctx(s))
    s.add_plan(9, 5, 555, 1, r.plan)
    out = route("remind me 5 min", ctx(s, reply_plan=s.plan_by_message(555)))
    assert out.kind == "asks" and "billy remind me 5 min before" in out.text


def test_mention_rows_keep_their_troop_words_and_order():
    s = Store(":memory:")
    r = route("land 23:59:59 <@2> nuke 0:30:00, <@2> chiefs 0:30:00", ctx(s))
    s.add_plan(9, 5, 555, 1, r.plan)
    route("remind me", ctx(s, author=4, reply_plan=s.plan_by_message(555)))
    assert [p.text for p in s.pending(9)] == [
        "send nuke at 23:29:59 (1st of 2 in this second)", "send chiefs at 23:29:59 (2nd of 2 in this second)",
    ]


def test_build_plans_say_start():
    s = Store(":memory:")
    r = route("palace must finish 23:00:00, build time 0:13:50", ctx(s))
    s.add_plan(9, 5, 555, 1, r.plan)
    out = route("remind me", ctx(s, reply_plan=s.plan_by_message(555)))
    assert "before the start" in out.text and "start building at 22:46:10" in out.text


def test_confirmations_name_the_clock_neutrally():
    out = route("remind me 5 min before 19:04:59 attack lands", ctx()).text
    assert "(5 min before **19:04:59**)" in out and "send at" not in out
    assert "(5 min after **19:04:59**)" in route("remind me 5 min after 19:04:59 to check reports", ctx()).text


@pytest.mark.parametrize("msg, want", [("help me", "help"), ("help with reminders", "help"), ("ping :)", "ping"),
                                       ("ping test", "ping"), ("ping me in 20 min x", "reminder")])
def test_loose_help_and_ping(msg, want):
    assert route(msg, ctx()).route == want


def test_no_alarm_offer_in_dms():
    r = route("land 23:59:59 tt 0:30:00", ctx(guild=None))
    assert "React ⏰" not in r.text and r.plan == []


@pytest.mark.parametrize("msg, want", [
    ("he hits in 0:50:00 and my travel is 0:20:00", "`billy land HH:MM:SS travel 0:20:00`"),
    ("follow home return 9:05 my travel 7:29", "`billy follow home: he hits HH:MM:SS, return 9:05, my travel 7:29`"),
    ("palace finishes in 1:00:00 build time 0:13:50", "`billy finish HH:MM:SS build time 0:13:50`"),
])
def test_missing_landing_time_suggests_the_right_command(msg, want):
    r = route(msg, ctx())
    assert r.kind == "asks" and want in r.text


# ---------------------------------------------------------------- answered late (after a restart)
def test_a_late_relative_reminder_counts_from_when_it_was_asked():
    s = Store(":memory:")
    r = route("remind me in 20 min to send def", ctx(s, asked_ts=NOW - 300))
    assert s.get(9, r.reminder_ids[0]).due_ts == pytest.approx(NOW + 900, abs=1)
    assert "**16:01:17** server time" in r.text and "away" not in r.text
    r = route("remind me in 1:00:00 to send chiefs", ctx(s, asked_ts=NOW - 600))
    assert s.get(9, r.reminder_ids[0]).due_ts == pytest.approx(NOW + 3000, abs=1)


def test_a_late_relative_reminder_whose_time_has_passed_goes_out_right_away():
    s = Store(":memory:")
    r = route("remind me in 5 min to send def", ctx(s, asked_ts=NOW - 600))
    assert s.get(9, r.reminder_ids[0]).due_ts == pytest.approx(NOW + 1, abs=0.01)
    assert "⚠️ That time (**15:41:17**, counted from when you asked) passed while I was away, so I'll ping right away." in r.text


def test_late_clock_reminders_and_send_times_are_about_now():
    s = Store(":memory:")
    r = route("remind me at 16:00:00 to send def", ctx(s, asked_ts=NOW - 600))
    assert s.get(9, r.reminder_ids[0]).due_ts == pytest.approx(datetime(2026, 12, 2, 16, 0, tzinfo=L).timestamp(), abs=1)
    assert route("land 16:30:00 tt 0:30:00", ctx(s, asked_ts=NOW - 600)).text == route("land 16:30:00 tt 0:30:00", ctx(s)).text


def test_a_late_clock_reminder_whose_time_passed_while_away_goes_out_right_away():
    s = Store(":memory:")
    r = route("remind me at 15:40:00 to send nuke", ctx(s, asked_ts=NOW - 600))  # asked at 15:36:17
    assert s.get(9, r.reminder_ids[0]).due_ts == pytest.approx(NOW + 1, abs=0.01)
    assert "⚠️ That time (**15:40:00**) passed while I was away, so I'll ping right away." in r.text
    assert "tomorrow" not in r.text
    r = route("remind me 5 min before 15:45:00 to send nuke", ctx(s, asked_ts=NOW - 600))
    assert "⚠️ That time (**15:40:00**) passed while I was away, so I'll ping right away." in r.text
    # the day is the one meant when it was asked: just before midnight, '00:05' is tonight's
    late_night = datetime(2026, 12, 3, 0, 10, tzinfo=L).timestamp()
    r = route("remind me at 00:05:00 to send def", ctx(s, now=late_night, asked_ts=late_night - 1200))
    assert s.get(9, r.reminder_ids[0]).due_ts == pytest.approx(late_night + 1, abs=0.01) and "passed while I was away" in r.text
    # a clock time that had already passed when it was asked gets the usual question
    r = route("remind me at 15:30:00 to send def", ctx(s, asked_ts=NOW - 600))
    assert r.kind == "asks" and "`15:30:00` was 6 min 17 s ago" in r.text  # as of when it was asked


# ---------------------------------------------------------------- update messages
def test_billy_updates_here_and_off():
    s = Store(":memory:")
    assert "Update messages are off" in route("updates", ctx(s)).text
    r = route("updates here", ctx(s))
    assert r.kind == "answer" and "update messages will appear here" in r.text and s.get_meta("updates_channel") == "5"
    assert "go to <#5>" in route("updates", ctx(s)).text
    r = route("updates off", ctx(s))
    assert r.text.startswith("🔕 OK, no more update messages") and s.get_meta("updates_channel") is None
    assert "already off" in route("updates off", ctx(s)).text
    assert route("post updates here!", ctx(s)).route == "updates" and s.get_meta("updates_channel") == "5"


def test_billy_updates_only_in_a_server_channel():
    r = route("updates here", ctx(guild=None))
    assert r.kind == "asks" and "only works in a server channel" in r.text


# ---------------------------------------------------------------- prepare() / route() and `billy ai`
@pytest.mark.parametrize("msg, mode, kind", [
    ("ping", "final", "ping"), ("help", "final", "help"), ("status", "final", "status"), ("ai", "final", "ai"),
    ("ai off", "final", "ai"), ("updates here", "final", "updates"), ("reminders", "final", "reminders"),
    ("cancel 2", "final", "reminders"), ("time", "final", "reminders"), ("remind me in 5 min x", "final", "reminders"),
    ("x" * (MAX_INPUT + 1), "final", "too_long"), ("hi", "chat", None), ("ai is cool", "chat", None),
    ("land 19:04:59 tt 3:06:08", "check", None), ("land 19.04.59 tt 3:06:08", "final", None),
    ("def 19:04:59 3:06:08 before the train", "rescue", None),
])
def test_prepare_sorts_messages_for_the_ai(msg, mode, kind):
    from billy.router import command_kind, prepare

    assert command_kind(msg) == kind and prepare(msg, ctx()).mode == mode


def test_route_is_prepare_plus_the_rules_only_finish():
    import asyncio

    from billy.router import finish, prepare, rules_reply

    for msg in ("land 19:04:59 tt 3:06:08", "def 19:04:59 3:06:08 before the train", "ping", "help"):
        c = ctx()
        a, b = route(msg, c), rules_reply(prepare(msg, c), c)
        f = asyncio.new_event_loop().run_until_complete(finish(prepare(msg, c), c, None, None))
        assert (a.text, a.kind, a.plan) == (b.text, b.kind, b.plan) == (f.text, f.kind, f.plan)


def test_billy_ai_without_a_key():
    for msg in ("ai", "AI", "ai status", "ai off", "ai on", "ai?"):
        r = route(msg, ctx())
        assert r.route == "ai" and r.kind == "answer" and "ANTHROPIC_API_KEY=..." in r.text
