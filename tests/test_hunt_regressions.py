"""Messages from an adversarial hunt (about 1,000 phrasings tried) that the parser used to get WRONG,
most of them with a confident wrong send time. Each must now give the right answer, or ask."""

import re

import pytest

from billy.reminders import ReminderError, parse_reminder, server_clock
from billy.reply import answer, chunks
from billy.understand import NotUnderstood, understand


def run(msg):
    """('send', time) | ('land', time) | ('list', {label: time}) | ('ask', message)"""
    try:
        out = answer(understand(msg))
    except NotUnderstood as e:
        return ("ask", str(e))
    first = out.splitlines()[0]
    if "list**" in first:
        rows = {}
        for line in out.splitlines()[1:]:
            m = re.search(r"\*\*(\d\d:\d\d:\d\d)[^*]*\*\* (.+?) \(", line)
            rows[m.group(2)] = m.group(1)
        return ("list", rows)
    time = re.search(r"# \*\*(\d\d:\d\d:\d\d)", out).group(1)
    return ("land" if first.startswith("🛬") else "send", time)


@pytest.mark.parametrize(
    "msg, want",
    [
        # send time given in words Billy didn't know -> landing (used to be a wrong SEND time)
        ("def left 15:58:51 tt 3:06:08", ("land", "19:04:59")),
        ("troops went out 16:12:40, travel 2:05:19", ("land", "18:17:59")),
        ("my def went at 11:11:11, travel 2:22:22", ("land", "13:33:33")),
        ("I clicked at 15:58:51, travel 3:06:08", ("land", "19:04:59")),
        ("clicked upgrade at 20:06:10, build time 0:13:50", ("land", "20:20:00")),
        ("departure 15:58:51 travel 3:06:08", ("land", "19:04:59")),
        ("sent my snipe at 15:58:51 travel 0:20:00", ("land", "16:18:51")),
        ("sent def with travel 3:06:08 at 15:58:51", ("land", "19:04:59")),
        ("at 15:58:51 i sent def with travel 3:06:08", ("land", "19:04:59")),
        ("sent def, at 15:58:51, travel 3:06:08", ("land", "19:04:59")),
        ("15:58:51 was my send, 3:06:08 travel", ("land", "19:04:59")),
        ("landing time for 15:58:51 send, tt 3:06:08", ("land", "19:04:59")),
        ("i sent 12k phalanx tt 3:06:08 at 15:58:51", ("land", "19:04:59")),
        ("sent from Hit Squad at 15:58:51, tt 3:06:08", ("land", "19:04:59")),
        ("my def leaves 15:58:51 travel 3:06:08", ("land", "19:04:59")),
        ("15:58:51 + 3:06:08", ("land", "19:04:59")),
        ("3:06:08 travel. 15:58:51 sent", ("land", "19:04:59")),
        # landing questions without "does/will"
        ("15:58:51 tt 3:06:08 eta?", ("land", "19:04:59")),
        ("15:58:51 tt 3:06:08 arrival?", ("land", "19:04:59")),
        ("15:58:51 tt 3:06:08 what time it lands?", ("land", "19:04:59")),
        ("15:58:51 tt 3:06:08 when will it be there", ("land", "19:04:59")),
        ("15:58:51 tt 3:06:08 when will the def from my capital land?", ("land", "19:04:59")),
        ("when does my 15:58:51 send land? tt 3:06:08", ("land", "19:04:59")),
        ("my def went out 15:58:51, 3:06:08 travel, when lands?", ("land", "19:04:59")),
        ("palace 20:06:10 build time 0:13:50, when done", ("land", "20:20:00")),
        ("started palace at 20:06:10, 0:13:50, when done?", ("land", "20:20:00")),
        ("sending 15:58:51 tt 3:06:08 when does it land", ("land", "19:04:59")),
        ("what time they land if i send 15:58:51 tt 3:06:08", ("land", "19:04:59")),
        # landing given, with send-ish words -> send time (some used to become a landing headline)
        ("when to leave to land 19:04:59 tt 3:06:08", ("send", "15:58:51")),
        ("what time do i leave to arrive 19:04:59 tt 3:06:08", ("send", "15:58:51")),
        ("when to start building to finish 20:20:00, build time 1:30:00", ("send", "18:50:00")),
        ("send def for 19:04:59 tt 3:06:08", ("send", "15:58:51")),
        ("send def on the 19:04:59 attack, tt 3:06:08", ("send", "15:58:51")),
        ("send def at the 19:04:59 hit tt 3:06:08", ("send", "15:58:51")),
        ("send at what time for 19:04:59 tt 3:06:08", ("send", "15:58:51")),
        ("def must be sent for the 19:04:59 attack, tt 3:06:08", ("send", "15:58:51")),
        ("send time? 19:04:59 tt 3:06:08", ("send", "15:58:51")),
        ("when to start? 20:20:00 build time 1:30:00", ("send", "18:50:00")),
        ("send def to cut 19:04:59 tt 3:06:08", ("send", "15:58:51")),
        ("def needs to be there 19:04:59 tt 3:06:08", ("send", "15:58:51")),
        ("we need to cut 19:04:59 tt 3:06:08", ("send", "15:58:51")),
        ("need def 19:04:59 3:06:08", ("send", "15:58:51")),
        # keywords after the time, in the same clause
        ("3:06:08 is the travel, 19:04:59 is the landing", ("send", "15:58:51")),
        ("0:13:50 build time, 20:20:00 finish", ("send", "20:06:10")),
        ("3:06:08 away, chiefs 19:04:59", ("send", "15:58:51")),
        ("06:12:30 is the hit, 0:45:12 is my tt", ("send", "05:27:18")),
        ("19:04:59 is the hit, 3:06:08 is my tt", ("send", "15:58:51")),
        ("chiefs 09:04:59, my def at A12 is 3:06:08 away", ("send", "05:58:51")),
        ("help me, def must land 19:04:59 tt 3:06:08", ("send", "15:58:51")),
        ("<@123456> sent me the attack: 19:04:59, my tt 3:06:08", ("send", "15:58:51")),
        ("catas on his resi land 19:04:59 tt 3:06:08", ("send", "15:58:51")),
        ("land:19:04:59 tt:3:06:08", ("send", "15:58:51")),
        ("hit at 19:04:59: tt 3:06:08", ("send", "15:58:51")),
        ("def must land 19:04:59 before the follow-up chiefs, tt 3:06:08", ("send", "15:58:51")),
        # follow-home phrasings
        ("he lands 16:41:06, his way home takes 9:05, mine takes 7:29", ("send", "16:42:42")),
        ("he hits 16:41:06, his troops need 9:05 to go home, I need 7:29", ("send", "16:42:42")),
        ("follow home: he hits 16:41:06, 9:05 back, I'm 7:29 away", ("send", "16:42:42")),
        ("follow home, he hits 16:41:06, he needs 9:05 to get back, I need 7:29", ("send", "16:42:42")),
    ],
)
def test_now_right(msg, want):
    assert run(msg) == want


@pytest.mark.parametrize(
    "msg, rows",
    [
        ("everyone left 19:00:00, Kalle 1:10:00, Pelle 0:55:30", {"Pelle": "19:55:30", "Kalle": "20:10:00"}),
        ("sent at 15:58:51: A12 3:06:08, B03 2:10:00", {"B03": "18:08:51", "A12": "19:04:59"}),
        ("sent at 15:58:51 - 3:06:08 A12, 2:10:00 cap, 1:00:00 B3", {"B3": "16:58:51", "cap": "18:08:51", "A12": "19:04:59"}),
        ("sent at 15:58:51, 3:06:08 A12, 2:00:00 B5", {"B5": "17:58:51", "A12": "19:04:59"}),
        ("send list for 19:04:59: A12 3:06:08, B 2:10:00", {"A12": "15:58:51", "B": "16:54:59"}),
        ("land:19:04:59 A 3:06:08 B 2:10:00", {"A": "15:58:51", "B": "16:54:59"}),
        ("land 19:04:59, Back Door 3:06:08, A12 2:10:15", {"Back Door": "15:58:51", "A12": "16:54:44"}),
        ("land 19:04:59, A12 3:06:08, B07 2:10:15, i'll be back in 10 min", {"A12": "15:58:51", "B07": "16:54:44"}),
        ("land 19:04:59, home 3:06:08, cap 2:10:00", {"home": "15:58:51", "cap": "16:54:59"}),
        ("land 19:04:59 3:06:08 (A12), 2:10:15 (B07), 0:55:00 (C03)", {"A12": "15:58:51", "B07": "16:54:44", "C03": "18:09:59"}),
        ("def must land 19:04:59:\nA12 3:06:08\nB5 2:00:00\nC3 1:00:00", {"A12": "15:58:51", "B5": "17:04:59", "C3": "18:04:59"}),
        ("land 19:04:59\n3:06:08 A12\n2:00:00 B5\n1:00:00 C3", {"A12": "15:58:51", "B5": "17:04:59", "C3": "18:04:59"}),
        ("07:04:59 landing, A12 3:06:08 travel, B5 2:00:00 travel", {"A12": "03:58:51", "B5": "05:04:59"}),
        ("land 19:04:59, def at A12 3:06:08, def at B5 2:00:00", {"A12": "15:58:51", "B5": "17:04:59"}),
        ("send times: A12 3:06:08, B5 2:00:00, land 19:04:59", {"A12": "15:58:51", "B5": "17:04:59"}),
        ("send list for 19:04:59 A 3:06:08 B 2:10:00 C 0:45:12", {"A": "15:58:51", "B": "16:54:59", "C": "18:19:47"}),
        ("the follow-up chiefs land 19:04:59, tt 3:06:08 and 2:10:15", {"#1": "15:58:51", "#2": "16:54:44"}),
    ],
)
def test_lists_now_right(msg, rows):
    kind, got = run(msg)
    assert kind == "list" and got == rows


@pytest.mark.parametrize(
    "msg",
    [
        "sent at 16:00 3:06:08",  # no seconds
        "land 19:05 3:06:08",
        "land 7:04:59 pm tt 3:06:08",  # am/pm
        "land 1s after 19:04:59 tt 3:06:08",  # offsets
        "attack lands 07:04:59, chiefs 07:05:00, my tt 3:06:08",  # second clock-looking time
        "A12 03:06:08 B07 02:10:15 -> 09:04:59",
        "travel 3:06:08 2:10:15 9:04:59",  # landing would be a guess by position
        "9:58:51 lands in 3:06:08",
        "rams running 19:04:59, A12 3:06:08",  # landing and travel look swapped
        "sned 15:58:51 tt 3:06:08",  # unknown word next to a guessed time
        "chiefs hit in 1:23:45, my def tt 0:45:12",  # a countdown, not a server time
        "his tt 3:06:08, he lands 19:04:59, my tt 1:00:00",  # his travel time in a send list
        "he hits 16:41:06, back home 16:50:11, my travel 7:29",  # home-arrival clock, not a return time
    ],
)
def test_now_asks(msg):
    assert run(msg)[0] == "ask"


NOW = 1_800_000_000.0  # 2027-01-15 08:00:00 London


def test_reminder_never_uses_a_landing_or_travel_time():
    with pytest.raises(ReminderError, match="looks like a landing time"):
        parse_reminder("remind me to send def landing 19:04:59 tt 3:06:08", NOW)
    r = parse_reminder("remind me in 10 min to send def landing 19:04:59", NOW)
    assert r.due_ts == NOW + 600 and r.text == "send def landing 19:04:59"


def test_reminder_in_hmm_asks_and_hmmss_is_relative():
    with pytest.raises(ReminderError, match="1 h 30 min or in 1 min 30 s"):
        parse_reminder("remind me in 1:30 to send chiefs", NOW)
    assert parse_reminder("remind me in 1:30:00 to send chiefs", NOW).due_ts == NOW + 5400


def test_reminder_polite_and_colon():
    assert parse_reminder("please remind me in 20 min to send", NOW).due_ts == NOW + 1200
    assert server_clock(parse_reminder("pls remind me 15:58:51 to send", NOW).due_ts) == "15:58:51"
    r = parse_reminder("remind me at 15:58:51: send def", NOW)
    assert server_clock(r.due_ts) == "15:58:51" and r.text == "send def"


def test_long_replies_are_split_for_discord():
    text = "**Send list**\n" + "\n".join(f"• **12:00:{i % 60:02d}** village number {i} (travel 1:00:00)" for i in range(120))
    parts = chunks(text)
    assert len(parts) > 1 and all(len(p) <= 2000 for p in parts)
    assert "\n".join(parts) == text


# --- round 2 of the hunt (after the hardening) -------------------------------------------------

@pytest.mark.parametrize(
    "msg, want",
    [
        # follow-home: "follow home" at the end, his/my ownership, "ret"
        ("16:41:06 9:05 7:29 follow home", ("send", "16:42:42")),
        ("hit 16:41:06 ret 9:05 tt 7:29 (follow home)", ("send", "16:42:42")),
        ("he hits 16:41:06 ret 9:05 my tt 7:29", ("send", "16:42:42")),
        ("he hits 16:41:06 his tt 9:05 my tt 7:29 follow home", ("send", "16:42:42")),
        ("follow home: he hits 16:41:06, his travel 9:05, mine 7:29", ("send", "16:42:42")),
        ("follow home: he hits 16:41:06, mine 7:29, his 9:05", ("send", "16:42:42")),
        ("follow home 16:41:06, return 9:05, travel 7:29", ("send", "16:42:42")),
        ("follow home 16:41:06 9:05 7:29", ("send", "16:42:42")),
        ("he hits 16:41:06 from A12\nReturn 9:05\nmy tt 7:29", ("send", "16:42:42")),
        # "+" with a word in between, "attack sent", build verbs, "landing time for"
        ("15:58:51 + tt 3:06:08", ("land", "19:04:59")),
        ("15:58:51 plus travel 3:06:08", ("land", "19:04:59")),
        ("palace 20:06:10 + build time 0:13:50", ("land", "20:20:00")),
        ("15:58:51 attack sent, tt 3:06:08", ("land", "19:04:59")),
        ("upgrade palace at 20:06:10, bt 0:13:50", ("land", "20:20:00")),
        ("landing time for 15:58:51 tt 3:06:08", ("land", "19:04:59")),
        ("give me the landing time, 15:58:51 tt 3:06:08", ("land", "19:04:59")),
        ("whats the landing time? 15:58:51 tt 3:06:08", ("land", "19:04:59")),
        ("when land 15:58:51 tt 3:06:08", ("land", "19:04:59")),
        ("def from A12\nSent 15:58:51\nTravel 3:06:08", ("land", "19:04:59")),
        ("sent 16:02:30 tt 2:22:22 lands when?", ("land", "18:24:52")),
        ("troops out at 15:58:51 travel 3:06:08 eta?", ("land", "19:04:59")),
        # backward statements that look like questions
        ("tt 3:06:08, 15:58:51 is the time when i sent", ("land", "19:04:59")),
        ("15:58:51 sent so it lands what time? tt 3:06:08", ("land", "19:04:59")),
        ("his eta is 19:04:59, my tt 3:06:08", ("send", "15:58:51")),
        ("his eta is 19:04:59, when do I send? tt 3:06:08", ("send", "15:58:51")),
        ("tt 3:06:08, 19:04:59 when the nuke lands", ("send", "15:58:51")),
        ("send def against the attack at 19:04:59, tt 3:06:08", ("send", "15:58:51")),
        ("land 13:37:00 tt 3:33:33 send when", ("send", "10:03:27")),
        ("Landing: 19:04:59 Travel: 3:06:08", ("send", "15:58:51")),
        ("my def takes 3:06:08 to get there, land 19:04:59", ("send", "15:58:51")),
        ("he hits 19:04:59, he has catas, my tt 3:06:08", ("send", "15:58:51")),
        ("wall done 20:20:00 0:13:50", ("send", "20:06:10")),
        # everyday words that used to make Billy ask
        ("enemy chiefs 13:37:00, tt 3:33:33", ("send", "10:03:27")),
        ("can u calc 21:14:07 tt 2:41:30", ("send", "18:32:37")),
        ("reinf 19:04:59 tt 3:06:08", ("send", "15:58:51")),
        ("arr 21:14:07 tt 2:41:30", ("send", "18:32:37")),
        ("attack comes 19:04:59 tt 3:06:08", ("send", "15:58:51")),
        ("02 under attack 19:04:59 tt 3:06:08", ("send", "15:58:51")),
    ],
)
def test_round2_now_right(msg, want):
    assert run(msg) == want


def test_round2_build_headline_for_buildings():
    assert answer(understand("wall done 20:20:00 0:13:50")).startswith("Start building at exactly:")


@pytest.mark.parametrize(
    "msg, rows",
    [
        ("land 19:04:59\n3:06:08 - A12\n2:00:00 - B5\n1:00:00 - C3", {"A12": "15:58:51", "B5": "17:04:59", "C3": "18:04:59"}),
        ("land 19:04:59\n- 3:06:08 A12\n- 2:10:15 B07\n- 1:00:00 C03", {"A12": "15:58:51", "B07": "16:54:44", "C03": "18:04:59"}),
        ("land 19:04:59\nKalle:3:06:08\nA12:2:10:15\nPelle:1:00:00", {"Kalle": "15:58:51", "A12": "16:54:44", "Pelle": "18:04:59"}),
        ("land 19:04:59 tonight 3:06:08 A12 2:10:15 B07", {"A12": "15:58:51", "B07": "16:54:44"}),
        ("land 19:04:59 kvis 3:06:08 blot 2:10:15, im going home now", {"kvis": "15:58:51", "blot": "16:54:44"}),
        ("def must land 19:04:59 before the chiefs follow, A12 3:06:08, B07 2:10:15", {"A12": "15:58:51", "B07": "16:54:44"}),
        ("sent all at 20:00:00, me 1:10:00, Kvis 0:55:30", {"Kvis": "20:55:30", "me": "21:10:00"}),
        ("op tonight at 19:04:59, A12 3:06:08, B07 2:10:15", {"A12": "15:58:51", "B07": "16:54:44"}),
        ("sent 15:58:51 tt 3:06:08 and 2:10:00 when do they land", {"#2": "18:08:51", "#1": "19:04:59"}),
        ("21:00:00 nuke 3:12:44 chiefs 2:51:10", {"nuke": "17:47:16", "chiefs": "18:08:50"}),
    ],
)
def test_round2_lists(msg, rows):
    kind, got = run(msg)
    assert kind == "list" and got == rows


@pytest.mark.parametrize(
    "msg",
    [
        "land one sec after 19:04:59 tt 3:06:08",  # offsets in words, glued, unit-less, Swedish
        "land a sec before 19:04:59, tt 3:06:08",
        "land 19:04:59+1s tt 3:06:08",
        "land 19:04:59 +1 tt 3:06:08",
        "land 1 sek after 19:04:59 tt 3:06:08",
        "land 1 sec early, attack 19:04:59, tt 3:06:08",
        "nuke lands 19:04:59 (2:14:33 left), my tt 3:06:08",  # countdowns next to a travel time
        "attack in 2:14:33, lands 19:04:59, my tt 3:06:08",
        "Arrival in 3:06:08 hrs. at 19:04:59, my tt 1:00:00",
        "land 19:04:59, 12:2:10 A12",  # a time Billy can't read is never dropped silently
    ],
)
def test_round2_asks(msg):
    assert run(msg)[0] == "ask"


def test_round2_reminders():
    r = parse_reminder("remind me in 10 min to send def that lands in 3:06:08", NOW)
    assert r.due_ts == NOW + 600
    assert server_clock(parse_reminder("remind me 5 min before 15:58:51 to send def", NOW).due_ts) == "15:53:51"
    with pytest.raises(ReminderError, match="30 what"):
        parse_reminder("remind me in 1h 30 to send", NOW)
    assert parse_reminder("remind me in an hour and a half to send", NOW).due_ts == NOW + 5400
    assert parse_reminder("could u remind me in 10 min", NOW).due_ts == NOW + 600
    assert parse_reminder("remind me in 5m30s to send", NOW).due_ts == NOW + 330
    assert server_clock(parse_reminder("ping me at 15:58:51 to send def", NOW).due_ts) == "15:58:51"
    r = parse_reminder("remind me 15:58:51 to send def for the 19:04:59 attack", NOW)
    assert server_clock(r.due_ts) == "15:58:51"


# --- round 3: blind natural sample, attacks on round-2 rules, regression sweep -----------------

@pytest.mark.parametrize(
    "msg, want",
    [
        ("16:41:06 9:05 7:29 follow", ("send", "16:42:42")),  # bare trailing "follow" (regressed in round 2)
        ("he hits 16:41:06, 9:05 home, I'm 7:29 away", ("send", "16:42:42")),
        ("he hits 16:41:06 9:05 back, 7:29 mine when his troops get home", ("send", "16:42:42")),
        ("hit his troops when they get home: incoming 16:41:06, they need 9:05 back, I need 7:29", ("send", "16:42:42")),
        ("follow home: he hits 16:41:06, A12 7:29, 9:05", ("send", "16:42:42")),
        ("his troops get home 18:30:00, my tt 0:40:00", ("send", "17:50:00")),  # home arrival = landing
        ("enemy eta - 19:04:59, my tt 3:06:08", ("send", "15:58:51")),  # "eta" statements
        ("eta of 19:04:59 my tt 3:06:08", ("send", "15:58:51")),
        ("eta on the chiefs 19:04:59 my tt 3:06:08", ("send", "15:58:51")),
        ("landing time for the nuke is 19:04:59, my tt 3:06:08", ("send", "15:58:51")),
        ("need arrival 19:04:59 tt 3:06:08", ("send", "15:58:51")),
        ("when to hit 19:04:59 tt 3:06:08", ("send", "15:58:51")),
        ("calc landing 15:58:51 tt 3:06:08", ("land", "19:04:59")),  # ... and questions
        ("eta if i send 15:58:51 tt 3:06:08", ("land", "19:04:59")),
        ("what will the landing be for 15:58:51 tt 3:06:08", ("land", "19:04:59")),
        ("landing when 15:58:51 tt 3:06:08", ("land", "19:04:59")),
        ("15:58:51 + travel time of 3:06:08", ("land", "19:04:59")),
        ("15:58:51 nuke leaves, tt 3:06:08", ("land", "19:04:59")),
        ("my def is off at 15:58:51, tt 3:06:08", ("land", "19:04:59")),
        ("def from A12 Left at 15:58:51, tt 3:06:08", ("land", "19:04:59")),
        ("sent everything that was ready at 15:58:51 tt 3:06:08", ("land", "19:04:59")),
        ("he sent at 15:58:51, tt 3:06:08 when does it hit", ("land", "19:04:59")),
        ("sent: 18:00:00 / tt: 0:33:33 / when land", ("land", "18:33:33")),
        ("nuke 19:04:59 send def tt 3:06:08", ("send", "15:58:51")),
        ("incomming 07:07:07 tt 0:50:50", ("send", "06:16:17")),
        ("inc on my 02 at 19:30:15 tt 0:44:30", ("send", "18:45:45")),
        ("he is upgrading wall, hit him 19:04:59 tt 3:06:08", ("send", "15:58:51")),
        ("chief him before he builds resi, land 19:04:59 tt 3:06:08", ("send", "15:58:51")),
        ("want palace done same sec as chiefs 20:20:00, bt 0:13:50", ("send", "20:06:10")),
        ("lands 20:00:00 tt 2:30h", ("send", "17:30:00")),  # hours unit
        ("hit 16:16:16 travel 2h 10m 5s", ("send", "14:06:11")),  # unit durations
        ("landing 10:30:00 tt 90 min", ("send", "09:00:00")),
        ("sent 14:14:14 tt 2h 15m", ("land", "16:29:14")),
        ("attack 19:04:59, tt 3:06:08, need def there when it lands", ("send", "15:58:51")),
    ],
)
def test_round3_now_right(msg, want):
    got = run(msg)
    assert got[0] == want[0] and (want[1] is None or got[1] == want[1])


def test_round3_build_headlines():
    assert answer(understand("want palace done same sec as chiefs 20:20:00, bt 0:13:50")).startswith("Start building")
    assert answer(understand("start the palace at what time if it must finish 20:20:00? 1:30:00")).startswith("Start building")
    assert answer(understand("he is upgrading wall, hit him 19:04:59 tt 3:06:08")).startswith("Troops needs")


@pytest.mark.parametrize(
    "msg, rows",
    [
        ("19:00:00 sent from Kalle 1:10:00 and Pelle 0:55:30", {"Pelle": "19:55:30", "Kalle": "20:10:00"}),
        ("land 19:04:59 my 3:06:08 kvis 2:10:15 blot 1:00:00 gl", {"#1": "15:58:51", "kvis": "16:54:44", "blot": "18:04:59"}),
        ("land 19:04:59 sharp 3:06:08 A12 2:10:15 B07 1:00:00 C03", {"A12": "15:58:51", "B07": "16:54:44", "C03": "18:04:59"}),
        ("land 19:04:59: 12|-34 3:06:08, 12|34 2:10:15", {"12|-34": "15:58:51", "12|34": "16:54:44"}),
        ("land 19:04:59, off 3:06:08, def 2:00:00", {"off": "15:58:51", "def": "17:04:59"}),
        ("land 19:04:59, Off 1 3:06:08, Def 1 2:10:15", {"Off 1": "15:58:51", "Def 1": "16:54:44"}),
        ("land 19:04:59\n1) A12 3:06:08\n2) B07 2:10:15", {"A12": "15:58:51", "B07": "16:54:44"}),
        ("land 19:04:59, A12: 3:06:08, B5:2:00:00, C3: 1:00:00", {"A12": "15:58:51", "B5": "17:04:59", "C3": "18:04:59"}),
        ("21:00:00 nuke 3:12:44 chiefs 2:51:10", {"nuke": "17:47:16", "chiefs": "18:08:50"}),
        ("land 19:04:59: Way Home 3:06:08, Rome 2:10:15", {"Way Home": "15:58:51", "Rome": "16:54:44"}),
        ("land 19:04:59, A12 3:06:08, B07 2:10:15 (troops just returned)", {"A12": "15:58:51", "B07": "16:54:44"}),
        ("land 19:04:59 3:06:08 2:10:15 then they come back home", {"#1": "15:58:51", "#2": "16:54:44"}),
        ("land 19:04:59, def from home 3:06:08 and from A12 2:10:00", {"home": "15:58:51", "A12": "16:54:59"}),
    ],
)
def test_round3_lists(msg, rows):
    kind, got = run(msg)
    assert kind == "list" and got == rows


@pytest.mark.parametrize(
    "msg",
    [
        "land 1 sec behind the nuke at 19:04:59, tt 3:06:08",  # offsets
        "land 19:04:59 (+1), tt 3:06:08",
        "land 1 hour before the nuke 19:04:59, tt 3:06:08",
        "Arrival in 2:14:33 hrs. at 19:04:59",  # countdowns
        "incoming in 1:23:45 h my def 0:45:12 away",
        "nuke lands 19:04:59, timer says 2:14:33, my tt 3:06:08",
        "15:58:51 i go, tt 3:06:08",  # unknown verbs next to a guessed time
        "server time now 15:58:51, tt 3:06:08",
        "send def on 19:04:59 tt 3:06:08",
        "he lands 19:04:59, 3:06:08 is his travel, mine is 1:00:00",
        "enemy sent 15:58:51 tt 3:06:08, my tt 1:00:00",
        "his attack is on its way 19:04:59 my tt 3:06:08",
        "follow the 19:04:59 attack: A12 3:06:08, B07 2:10:15",
        "land 19:04:59 tt 3:06:08, online from 18:00",
        "lands 19:04:59\nmain 3.06.08\n02 2:10:15\n03 1:00:00",  # dotted times: ask for colons
        "hits at 12.34.56 travel 1.11.11",
        "when it lands 15:58:51 tt 3:06:08",
    ],
)
def test_round3_asks(msg):
    assert run(msg)[0] == "ask"


def test_round3_reminders():
    assert server_clock(parse_reminder("remind me a minute before 15:58:51 to send", NOW).due_ts) == "15:57:51"
    assert server_clock(parse_reminder("remind me 5 min before send at 15:58:51", NOW).due_ts) == "15:53:51"
    assert server_clock(parse_reminder("remind me 1h 30m before 15:58:51 to send", NOW).due_ts) == "14:28:51"
    assert server_clock(parse_reminder("remind me 2 min prior to 15:58:51", NOW).due_ts) == "15:56:51"
    assert server_clock(parse_reminder("remind me 1 min before my send at 15:58:51", NOW).due_ts) == "15:57:51"
    assert server_clock(parse_reminder("remind me at 15:58:51 minus 2 min", NOW).due_ts) == "15:56:51"
    assert parse_reminder("remind me in an hour and 10 min to send", NOW).due_ts == NOW + 4200
    with pytest.raises(ReminderError, match="30 what"):
        parse_reminder("remind me in 1h 30 send def", NOW)
    with pytest.raises(ReminderError, match="looks like a landing time"):
        parse_reminder("remind me to send def, attack lands in 2:14:33", NOW)
    r = parse_reminder("remind me at 15:58:51 to send def, it lands in 3:06:08", NOW)
    assert server_clock(r.due_ts) == "15:58:51" and "lands in 3:06:08" in r.text
    r = parse_reminder("remind me tomorrow at 08:30:00 to send the op", NOW)  # NOW is 08:00 London
    assert r.due_ts - NOW > 86_400
    assert parse_reminder("remindme in 10 min", NOW).due_ts == NOW + 600
    assert parse_reminder("set reminder in 10 min", NOW).due_ts == NOW + 600
    assert parse_reminder("kindly remind me in 10 min", NOW).due_ts == NOW + 600
    # the offset is applied before deciding today/tomorrow: 10 min after 07:55:00 is still today (08:05)
    assert parse_reminder("remind me 10 min after 07:55:00 to send", NOW).due_ts == NOW + 300


# --- round 4: fresh blind sample (200 messages: 0 wrong send times) and attacks on round-3 rules ----

@pytest.mark.parametrize(
    "msg, want",
    [
        ("16:41:06 9:05 7:29 follow pls", ("send", "16:42:42")),
        ("he hits 16:41:06 9:05 7:29 when his troops get home", ("send", "16:42:42")),
        ("16:41:06 hit, 9:05 return, 7:29 my travel", ("send", "16:42:42")),
        ("follow home: he hits 16:41:06, 7:29 from A12, 9:05", ("send", "16:42:42")),
        ("sent the last wave 15:58:51 tt 3:06:08", ("land", "19:04:59")),
        ("15:58:51 chiefs go tt 3:06:08", ("land", "19:04:59")),
        ("what time do my troops land if i sent them 17:30:45 and tt 2:44:30", ("land", "20:15:15")),
        ("time of arrival for 15:58:51 tt 3:06:08", ("land", "19:04:59")),
        ("land 19:04:59 tt 2 hours and 10 min", ("send", "16:54:59")),
        ("lands 20:00:00 tt 2h30", ("send", "17:30:00")),
        ("lands 20:00:00 tt 2,5h", ("send", "17:30:00")),
        ("need def landing for 19:04:59 tt 3:06:08", ("send", "15:58:51")),
        ("need landing at 19:04:59 tt 3:06:08", ("send", "15:58:51")),
        ("def for kvis 18:22:41 tt 1:47:09", ("send", "16:35:32")),
        ("noble train lands 16:16:16. my def needs 03:12:45 to get there", ("send", "13:03:31")),
        ("land 19:04:59 (-12|34) tt 3:06:08", ("send", "15:58:51")),
        ("landing 15:45:00 travels: Lund 0:22:10, Malmö 0:41:55, Ystad 1:05:33", ("list", None)),
        ("lands 19:00:00 tt: north 1:00:00, south 0:30:00", ("list", None)),
        ("building needs to be done before the attack 03:30:00, build 2:00:00", ("send", "01:30:00")),
        ("wall must be done before the attack 19:04:59, takes 0:13:50", ("send", "18:51:09")),
        ("sawmill finishes 20:20:00 takes 0:45:00", ("send", "19:35:00")),
    ],
)
def test_round4_now_right(msg, want):
    got = run(msg)
    assert got[0] == want[0] and (want[1] is None or got[1] == want[1])


@pytest.mark.parametrize(
    "msg",
    [
        "building needs to be done before the attack 03:30:00, build 2:00:00",
        "resi must be ready when chiefs land 03:30:00 build 2:00:00",
        "wall 20 must finish same sec as nukes land 03:30:00, takes 2:00:00 to build",
    ],
)
def test_round4_builds_get_the_build_headline(msg):
    assert answer(understand(msg)).startswith("Start building at exactly:")


@pytest.mark.parametrize(
    "msg, rows",
    [
        ("send list lands 16:00:00 // 01. 0:30:00 // 02. 0:45:00", {"01": "15:30:00", "02": "15:15:00"}),
        ("def lands 17:17:17 from 3 vills 0:17:17, 1:17:17, 2:17:17", {"#1": "17:00:00", "#2": "16:00:00", "#3": "15:00:00"}),
        ("hits 10:20:30 tts: 0:10:10 0:20:20 0:30:30", {"#1": "10:10:20", "#2": "10:00:10", "#3": "09:50:00"}),
        ("lands 16:00:00, i have def in 3 villages: 0:20:00 / 0:40:00 / 1:20:00",
         {"#3": "14:40:00", "#2": "15:20:00", "#1": "15:40:00"}),
        ("land 19:04:59, from my cap 3:06:08, from my 02 2:10:15", {"cap": "15:58:51", "02": "16:54:44"}),
        ("def needs to land 19:04:59, tt for A12 and B5 is 3:06:08 and 2:00:00", {"#1": "15:58:51", "#2": "17:04:59"}),
        ("land 19:04:59, 4 more follow, tt 3:06:08 and 2:10:15", {"#1": "15:58:51", "#2": "16:54:44"}),
        ("landing 15:45:00 travels: Lund 0:22:10, Malmö 0:41:55, Ystad 1:05:33",
         {"Ystad": "14:39:27", "Malmö": "15:03:05", "Lund": "15:22:50"}),
    ],
)
def test_round4_lists(msg, rows):
    kind, got = run(msg)
    assert kind == "list" and got == rows


@pytest.mark.parametrize(
    "msg",
    [
        "land 19:04:59 minus 1, tt 3:06:08",  # offsets without units
        "def must land before the chiefs 19:05:00 tt 3:06:08",  # the time belongs to the chiefs
        "my troops get home 18:30:00, tt 0:40:00",  # whose troops?
        "nuke lands 19:04:59 (2:14:33 away), my tt 3:06:08",  # countdown in brackets
        "brb 10 min, land 19:04:59 tt 3:06:08, 2:10:15",  # a stray "10 min" next to H:MM:SS travel times
    ],
)
def test_round4_asks(msg):
    assert run(msg)[0] == "ask"


def test_round4_reminders():
    assert server_clock(parse_reminder("remind me 5 min before i have to send my def at 15:58:51", NOW).due_ts) == "15:53:51"
    assert server_clock(parse_reminder("remind me 15:58:51-5min", NOW).due_ts) == "15:53:51"
    assert parse_reminder("remind me in 2 days to check", NOW).due_ts == NOW + 2 * 86400
    with pytest.raises(ReminderError, match="weekdays"):
        parse_reminder("remind me monday at 08:00 to send the op", NOW)


# --- a unit travel time followed by punctuation or a stray number (found in the AI review) ----------------

@pytest.mark.parametrize(
    "msg, want",
    [
        # the minutes used to be dropped before a comma or full stop: travel 2:00:00, send 17:04:59
        ("land 19:04:59, travel 2h58, thanks", ("send", "16:06:59")),
        ("land 19:04:59 travel 2h58.", ("send", "16:06:59")),
        ("travel 2h58, land 19:04:59", ("send", "16:06:59")),
        ("land 19:04:59, tt 2h58; ok", ("send", "16:06:59")),
        ("land 19:04:59 travel 2h58", ("send", "16:06:59")),
        # a colon after the minutes dropped them too (found while writing the docs): send 17:04:59
        ("land 19:04:59 travel 2h30:", ("send", "16:34:59")),
        ("travel 2h30: land 19:04:59", ("send", "16:34:59")),
        ("land 19:04:59, tt 2h30:, thanks", ("send", "16:34:59")),
        ("land 19:04:59 travel 2h30m:", ("send", "16:34:59")),
        # what still reads as it did
        ("land 19:04:59 travel 2h:", ("send", "17:04:59")),
        ("land 19:04:59 travel 30m:", ("send", "18:34:59")),
        ("land 19:04:59 travel 2h30m5s:", ("send", "16:34:54")),
        ("land 19:04:59 travel 45min30s", ("send", "18:19:29")),
        ("land 19:04:59 travel 2h30s", ("send", "17:04:29")),  # 2 h 30 s, as written
        ("land 19:04:59 travel (2h30)", ("send", "16:34:59")),
    ],
)
def test_unit_minutes_before_punctuation_are_read(msg, want):
    assert run(msg) == want


@pytest.mark.parametrize(
    "msg",
    [
        "land 19:04:59 travel 2h 58",  # a number after the hours that isn't marked as minutes
        "land 19:04:59 travel 2h 58, thanks",
        "land 19:04:59 travel 2h58.5",
        # each of these used to give a confidently wrong send time: the number after the duration was dropped
        "land 19:04:59 travel 2h 30:",  # 2:00:00
        "land 19:04:59 travel 2h:30",  # 2:00:00
        "land 19:04:59 travel 2h.30",  # 2:00:00
        "land 19:04:59 travel 2h,30",  # 2:00:00
        "land 19:04:59 travel 2h/30",  # 2:00:00
        "land 19:04:59 travel 45m30",  # 0:45:00
        "land 19:04:59 travel 45m 30",  # 0:45:00
        "land 19:04:59 travel 45 min 30",  # 0:45:00
        "land 19:04:59 travel 30m5",  # 0:30:00
        "land 19:04:59 travel 1h5m30",  # 1:05:00
        "land 19:04:59 travel 2h30m5",  # 2:30:00
        "land 19:04:59 travel 2h30m5:",  # 2:30:00
        "land 19:04:59 travel 2h 30m 5",  # 2:30:00
    ],
)
def test_a_number_after_unit_hours_is_never_dropped(msg):
    kind, text = run(msg)
    assert kind == "ask" and "exactly" in text


@pytest.mark.parametrize(
    "msg, want",
    [
        ("Kvis 2h30, 2nd vill 1h45, land 19:04:59", 2),  # a number with letters of its own is a word
        ("tt 2h30/1h45 land 19:04:59", 2),  # a number with its own unit is the next duration
        ("1) 2h30 2) 1h45 land 19:04:59", 2),  # list numbers
        ("tt 2h30, 1:45:00 land 19:04:59", 2),  # an H:MM:SS right after
    ],
)
def test_what_follows_a_unit_duration_and_isnt_part_of_it_is_left_alone(msg, want):
    from billy.understand import understand

    assert len(understand(msg).durations) == want


# --- round 5: unit durations, numbers next to times, offsets, countdowns, corrections, days and zones ---------
# (~3,400 hunt messages over three angles, 42 finding groups H1..H42; the examples are in the corpus as hunt5/*)

@pytest.mark.parametrize(
    "msg, want",
    [
        # H1/H23/H33: the parts of ONE duration joined by dots, commas, ", and", "and", "&", "n" (used to be a list)
        ("land 19:04:59 travel 2 hrs. 30 mins.", ("send", "16:34:59")),
        ("land 19:04:59 tt 1hr. 45min. 10sec.", ("send", "17:19:49")),
        ("land 19:04:59 travel 2 hours, 30 minutes, and 15 seconds", ("send", "16:34:44")),
        ("land 19:04:59 travel 1h n 5m", ("send", "17:59:59")),
        ("land 19:04:59 travel 3 h & 6 m & 8 s", ("send", "15:58:51")),
        ("land 19:04:59 travel 1h and5m", ("send", "17:59:59")),
        ("land 19:04:59 travel 1h30 5s", ("send", "17:34:54")),
        ("land 19:04:59 travel 2h30 15s", ("send", "16:34:44")),
        ("sent at 15:58:51 travel 2 hrs. 30 mins.", ("land", "18:28:51")),
        # H2/H34: glued ':' '.' '_' between the parts (everything after the first part used to be dropped)
        ("land 19:04:59 travel 2h:30m", ("send", "16:34:59")),
        ("land 19:04:59 tt 3h.6m.8s", ("send", "15:58:51")),
        ("land 19:04:59 tt 3h_6m_8s", ("send", "15:58:51")),
        ("land 19:04:59 travel 45m:30s", ("send", "18:19:29")),
        ("finish 19:04:59 bt 1h.5m.3s", ("send", "17:59:56")),
        # H5: Swedish and short units
        ("land 19:04:59 tt 1h 7min 3sek", ("send", "17:57:56")),
        ("land 19:04:59 travel 2h 30mn", ("send", "16:34:59")),
        ("land 19:04:59 travel 7 minuter 29 sekunder", ("send", "18:57:30")),
        # H6/H7/H35: hours as words, "and a half", "and a quarter"
        ("land 19:04:59 takes me an hour 20 min", ("send", "17:44:59")),
        ("land 19:04:59 travel two hours 12 min 5 sec", ("send", "16:52:54")),
        ("land 19:04:59 travel an hour and a half", ("send", "17:34:59")),
        ("land 19:04:59 travel 1h and a half", ("send", "17:34:59")),
        ("land 19:04:59 travel 1 hour and a quarter", ("send", "17:49:59")),
        ("land 19:04:59 travel half an hour and 5 min", ("send", "18:29:59")),
        # decimals that are exact: one digit, or a two-digit fraction of 60 or more that is a multiple of 5
        ("land 19:04:59 travel 2.5h", ("send", "16:34:59")),
        ("land 19:04:59 travel 1.75h", ("send", "17:19:59")),
        ("land 19:04:59 travel 2.5h 10s", ("send", "16:34:49")),
        # H11: Discord markup around unit durations, stripped like it is for clocks
        ("land 19:04:59 travel _2h 30m_", ("send", "16:34:59")),
        ("land 19:04:59 travel __2 h 30 m 5 s__", ("send", "16:34:54")),
        ("land 19:04:59 travel _2:30 h_", ("send", "16:34:59")),
        ("land 19:04:59 travel ***2h 30m***", ("send", "16:34:59")),
        ("land 19:04:59 travel '2h30m'", ("send", "16:34:59")),
        # H22: H:MM with an hours unit, then seconds
        ("land 19:04:59 travel 2:30h 15s", ("send", "16:34:44")),
        ("land 19:04:59 travel 2:30 hours and 15 seconds", ("send", "16:34:44")),
        ("land 19:04:59 travel 3:06h8s", ("send", "15:58:51")),
        ("land 19:04:59 travel 1:30h 15s", ("send", "17:34:44")),
        # H15: a label with its colon glued to the time
        ("land 19:04:59\ncap:2h30m\nv2: 1h45m", ("list", {"cap": "16:34:59", "v2": "17:19:59"})),
    ],
)
def test_round5_unit_durations_are_read_as_one_time(msg, want):
    assert run(msg) == want


@pytest.mark.parametrize(
    "msg",
    [
        # separators that don't say "one duration", parts out of order, two durations in one
        "land 19:04:59 tt 3 hours; 6 minutes; 8 seconds",
        "land 19:04:59 travel 2h | 30m",
        "land 19:04:59 travel 2h/30m",
        "land 19:04:59 travel 2h \N{EM DASH} 30m",
        "land 19:04:59 travel 2h\n30m",
        "land 19:04:59 tt 06m 08s 3h",
        "land 19:04:59 travel 1h 45m 30m",
        "land 19:04:59 travel 1.5h 30m",
        # H14: a comma list of unit times (one village each, or one duration?)
        "land 19:04:59 tts 1h, 45m, 30m",
        "land 19:04:59 tts 2h, 45m and 30m",
        # H8/H9/H10/H40: fractions, days, two-digit decimals
        "land 19:04:59 travel 1/2 h",
        "land 19:04:59 travel 1 1/2 hours",
        "land 19:04:59 travel 1d 2h 30m",
        "land 19:04:59 travel 1 day 2:06:08",
        "land 19:04:59 travel 2.30h",
        "land 19:04:59 tt 1.45h",
        "land 19:04:59 tt 12.30 min",
        "land 19:04:59 travel 2.125h",
        # unknown, typo or foreign units, quote marks
        "land 19:04:59 travel 2hs 30min",
        "land 19:04:59 travel 2 hous 30 min",
        "land 19:04:59 tt 1t 7m 3s",
        "land 19:04:59 travel 1h 20mints",
        "land 19:04:59 travel 2h30'15\"",
        # not exact
        "land 19:04:59 travel 2h30ish",
        "land 19:04:59 travel 1h 30m and change",
        "land 19:04:59 travel 3:06:08 or so",
        "land 19:04:59 tt 3:06:08 + a few secs",
    ],
)
def test_round5_unit_durations_that_ask(msg):
    assert run(msg)[0] == "ask"


@pytest.mark.parametrize(
    "msg",
    [
        # DESIGN 1: a number touching a time that isn't part of it asks (H3, H4, H32, H42, H27)
        "land 19:04:59 travel 2 hours and 30",
        "land 19:04:59 travel 2h & 30",
        "land 19:04:59 travel 45m + 30",
        "land 19:04:59 tt 3 hrs 6 mins & 8",
        "land 19:04:59 travel 2 hours with 30",
        "land 19:04:59 travel 2 h n 30",
        "follow home 16:41:06 his return 1h and 9, my travel 7:29",
        "land 19:04:59 (tt 2h 30)",
        "land 19:04:59, A12 (2h 30), B7 (1h 45)",
        "land 1 9:04:59 tt 3:06:08",
        "land 19:04:59 tt 1 3:06:08",
        "land 19:04:59 tt 3:06:08 9",
        "land 19:04:59 tt 2:47 33",
        "land 19:04:59 travel 2h30 3 nukes",
        "land 19:04:59 travel 2h 30 vill 2",
        "land 19:04:59\n1.3:06:08\n2.2:10:15",
        "land 19:04:59\n1 - 3:06:08\n2 - 2:10:15",
    ],
)
def test_round5_a_number_touching_a_time_asks(msg):
    assert run(msg)[0] == "ask"


@pytest.mark.parametrize(
    "msg, want",
    [
        # what touches a time and is still fine: counts, labels, list numbering, ".000", percent bonuses
        ("land 19:04:59 travel 2h30m with 3 waves", ("send", "16:34:59")),
        ("land 19:04:59, 15 fields, travel 2h30m", ("send", "16:34:59")),
        ("land 19:04:59, 3 waves, tt 3:06:08", ("send", "15:58:51")),
        ("land 19:04:59 tt 3:06:08 with 20% boots", ("send", "15:58:51")),
        ("land 19:04:59.000 tt 3:06:08", ("send", "15:58:51")),
        ("land 19:04:59 x2 cata, my tt 3:06:08", ("send", "15:58:51")),
        ("land 19:04:59\n1) 3:06:08\n2) 2:10:15", ("list", None)),
        ("land 19:04:59\n1. 3:06:08\n2. 2:10:15", ("list", None)),
        ("land 19:04:59\n3:06:08 - 01\n2:10:15 - 02", ("list", None)),
        ("land 19:04:59\nA12 2h30\nv3 1h45m10s\nx3 45min", ("list", {"A12": "16:34:59", "v3": "17:19:49", "x3": "18:19:59"})),
        ("land 19:04:59 tts 2h30m / 1h45m10s / 45m", ("list", None)),
        ("land 19:04:59 travel 3:06:08 and some troops", ("send", "15:58:51")),
    ],
)
def test_round5_numbers_that_are_not_part_of_a_time_are_left_alone(msg, want):
    got = run(msg)
    if want[1] is None:
        assert got[0] == "list"
    else:
        assert got == want


@pytest.mark.parametrize(
    "msg",
    [
        # DESIGN 3: broken clocks (H17, H27, H37), unknown hours markers (H21), decimals after a clock (H25)
        "land 19:04:59 travel 3:06;08",
        "incoming 19:04:59 my travel 3.06:08",
        "cut 19:04:59 from my cap, tt 3::06:08",
        "def must land 19:04:59, travel time 3:06 08",
        "land 19:04:59 travel 3:06.08",
        "land 19:04:59 travel 3:06,08 pls",
        "follow home 16:41:06 his return 3:06 08, my travel 0:07:29",
        "land 19:04:59\nA 3:06:08\nB 2;10;15\nC 1:05:33",
        "land 19:04:59\nA 3:06:08\nB 2 10 15\nC 1:05:33",
        "land 19:04:59\nA 3:06:08\nB 21015\nC 1:05:33",
        "land 19:04:59 travel 3:06 hs",
        "land 19:04:59 travel 3:06 (hh:mm)",
        "land 19:04:59 travel 3:06 tim",
        "land 19:04:59 travel 3:06 housr",
        "land 19:04:59 travel 3:06h 08",
        "land 19:04:59 travel 3:06:08.5",
        "land 19:04:59 travel 3.5:06:08",
        "land 19:04:59.5 travel 3:06:08",
    ],
)
def test_round5_clock_tokens_that_ask(msg):
    assert run(msg)[0] == "ask"


@pytest.mark.parametrize(
    "msg",
    [
        # DESIGN 4: offsets and arithmetic (H19, H20, H26, H31, H36, H39, H41)
        "land 19:04:59 travel 3:06:08 + 1",
        "land 19:04:59 + 1 travel 3:06:08",
        "land 19:04:59 (+ 1) travel 3:06:08",
        "land 19:04:59 (-1) tt 3:06:08",
        "land 19:05:00 \N{MINUS SIGN}1 tt 3:06:08",
        "land 19:05:00 \N{EN DASH}1 tt 3:06:08",
        "land 19:04:59 \N{PLUS-MINUS SIGN}1 travel 3:06:08",
        "land 19:04:59 + a sec tt 3:06:08",
        "land a sec b4 19:05:00 tt 3:06:08",
        "land just b4 19:05:00 tt 3:06:08",
        "land 19:05:00 less a sec tt 3:06:08",
        "land 19:04:55 + four secs tt 3:06:08",
        "land 19:04:59 travel 3:06:08 + 0:00:01",
        "land 19:04:59 travel 3:06:08 minus 0:00:01",
        "finish 19:04:59 bt 1:05:03 + 1:12:40",
        "land 19:04:59 tt 3:06:08 x2",
        "land 19:04:59 tt 1:33:04 times 2",
        "land 19:04:59 tt 9:18:24 /3",
        "land 19:04:59 travel 3:06:08 x1.5",
        "land 19:04:59 tt 3:06:08 but 20% faster with boots",
        "land 19:04:59 tt 9:18:24 on 1x, server is 3x",
        "land 19:04:59 tt 3:06:08, send 4 waves with 1 sec gap",
        "land 19:04:59 tt 3:06:08 i need 2 sec to click",
        "land 19:04:59\nnuke 3:06:08\ncleaner 3:06:08 (land 1 sec b4)",
    ],
)
def test_round5_offsets_and_arithmetic_ask(msg):
    assert run(msg)[0] == "ask"


@pytest.mark.parametrize(
    "msg",
    [
        # DESIGN 5: countdowns (H12, H13, H28)
        "lands 2:14:33 from now, tt 1:05:00",
        "02:14:33 till impact, tt 1:05:00",
        "incoming: 2:14:33 hrs, tt 1:05:00",
        "hits within 02:14:33, tt 1:05:00",
        "land 19:04:59, eta 2h10m",
        "my eta 1h5m, land 19:04:59",
        "arrives in 1h 5m, tt 0:30:00",
        "land 19:04:59, cap 1h 5m, v2 in 45m",
        "land 19:04:59 tt 1h 5m, enemy is 2h 10m away",
        # DESIGN 6: corrections (H16, H24, H38)
        "land 19:04:59 travel ~~3:06:08~~ 3:06:10",
        "land 19:04:59 travel 3:06:08 edit: 3:06:09",
        "land 19:04:59 travel 3:06:09 (not 3:06:08)",
        "land 19:04:59 travel 3:06:08 i mean 3:06:09",
        "land 19:04:59 tt 3:06:08 *3:06:10",
        "land 19:04:59 tt 3:06:08 no wait 3:06:10",
        "land 19:04:59 travel 3:06:08 sorry 3:06:09",
        "land 19:04:59 travel not 3:06:08 but 3:06:09",
        "land 19:04:59 travel 2h30m not 3h",
        # DESIGN 7: dates, weekdays and time zones other than server time (H29, H30)
        "land 5 dec 19:04:59 tt 3:06:08",
        "land 05.12. 19:04:59 tt 3:06:08",
        "land 19:04:59 2026-12-05 tt 3:06:08",
        "land 19:04:59 on saturday tt 3:06:08",
        "land 19:04:59 in 2 days tt 3:06:08",
        "land 19:04:59 tomorrow, sent yesterday, tt 3:06:08",
        "land 20:04:59 CET tt 3:06:08",
        "land 20:04:59 swedish time, tt 3:06:08",
        "land 20:04:59 my time tt 3:06:08",
        "land 19:04:59 GMT+1 tt 3:06:08",
        "land 14:04:59 EST tt 3:06:08",
        "land 19:04:59 UTC tt 3:06:08",
    ],
)
def test_round5_countdowns_corrections_dates_and_zones_ask(msg):
    assert run(msg)[0] == "ask"


@pytest.mark.parametrize(
    "msg, want",
    [
        ("land 19:04:59 server time tt 3:06:08", ("send", "15:58:51")),
        ("land 19:04:59 ST tt 3:06:08", ("send", "15:58:51")),
        ("land 19:04:59 london time, tt 3:06:08", ("send", "15:58:51")),
        ("A12 3:06:08 B07 2:10:15 -> 19:04:59", ("list", {"A12": "15:58:51", "B07": "16:54:44"})),
        ("land 19:04:59\n* 3:06:08 A12\n* 2:10:15 B07", ("list", {"A12": "15:58:51", "B07": "16:54:44"})),
    ],
)
def test_round5_what_still_answers(msg, want):
    assert run(msg) == want


def test_round5_tomorrow_and_yesterday_must_match_the_day_billy_places():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from billy.reply import compose

    morning = datetime(2026, 12, 2, 10, 0, tzinfo=ZoneInfo("Europe/London")).timestamp()
    evening = datetime(2026, 12, 2, 22, 0, tzinfo=ZoneInfo("Europe/London")).timestamp()
    # in the morning, the next 19:04:59 is today's: "tomorrow" would be a day early (and so would the reminder)
    for msg in ["land 19:04:59 tomorrow tt 3:06:08", "land tomorrow 19:04:59 tt 3:06:08",
                "finish 19:04:59 tomorrow bt 1:05:03"]:
        with pytest.raises(NotUnderstood, match="tomorrow"):
            compose(understand(msg), morning)
    # late in the evening the next 07:04:59 IS tomorrow's: answered
    assert "**03:58:51" in compose(understand("gn, tomorrow land 07:04:59 tt 3:06:08"), evening).text
    # yesterday: a send that happened yesterday is fine, one that Billy would place today asks
    assert "**19:04:59" in compose(understand("sent at 15:58:51 yesterday tt 3:06:08"), morning).text
    with pytest.raises(NotUnderstood, match="yesterday"):
        compose(understand("sent at 09:00:00 yesterday tt 3:06:08"), morning)
    with pytest.raises(NotUnderstood, match="yesterday"):
        compose(understand("land 19:04:59 yesterday tt 3:06:08"), morning)


@pytest.mark.parametrize(
    "msg, want",
    [
        # H18: markup, brackets or quotes around "send + travel" used to flip it into a landing (a wrong send time)
        ("**15:58:51** + **3:06:08**", ("land", "19:04:59")),
        ("(15:58:51) + (3:06:08)", ("land", "19:04:59")),
        ("[15:58:51] + [3:06:08]", ("land", "19:04:59")),
        ("'15:58:51' + '3:06:08'", ("land", "19:04:59")),
        ("15:58:51 + `3:06:08`", ("land", "19:04:59")),
        ("15:58:51 + (my tt 3:06:08)", ("land", "19:04:59")),
        ("15:58:51 + (tt) 3:06:08", ("land", "19:04:59")),
        ("15:58:51 + + 3:06:08", ("land", "19:04:59")),
        ("15:58:51 \N{FULLWIDTH PLUS SIGN} 3:06:08", ("land", "19:04:59")),
    ],
)
def test_round5_send_plus_travel_is_forward(msg, want):
    assert run(msg) == want


@pytest.mark.parametrize(
    "msg",
    [
        "land 19:04:59 travel 2 hrs. 30 mins.",
        "land 19:04:59 travel 2h30 15s, v2 1:30h 15s",
        "land 19:04:59 travel _2h 30m_",
        "land 19:04:59 travel an hour and a half",
        "15:58:51 + (tt) 3:06:08",
    ],
)
def test_round5_time_tokens_are_the_ones_understand_uses(msg):
    from billy.understand import time_tokens

    _, tokens = time_tokens(msg)
    req = understand(msg)
    used = [t for t in (req.target, req.sent, req.his_return) if t] + [d for _, d in req.durations]
    assert sorted(t.text for t in tokens) == sorted(used)


def test_round5_a_countdown_in_brackets_after_the_landing_answers_or_asks():
    # "(in 2h 10m)" restates the landing, and may contradict it (the corpus accepts an ask too)
    out = run("land 19:04:59 (in 2h 10m) travel 1h 5m")
    assert out == ("send", "17:59:59") or out[0] == "ask"


# --- round 5 review fixes (three reviewers: replay of the hunt, needless asks, fresh attacks) -------------------

@pytest.mark.parametrize(
    "msg",
    [
        # send + travel with an arrow, a bar or bars around the travel: which is the send time? (was a wrong send time)
        "15:58:51 -> + 3:06:08", "15:58:51 => + 3:06:08", "15:58:51 | + 3:06:08", "15:58:51 + |3:06:08|",
        # an unknown or typo'd hours word, or letters glued to the hours, before the minutes (the hours were dropped)
        "land 19:04:59 travel 2 hiurs 30 min", "land 19:04:59 travel 2 hpurs 30 mins", "land 19:04:59 travel 2 hts 30 min",
        "land 19:04:59 travel 2 jrs 30 min", "land 19:04:59 travel 2u 30m", "land 19:04:59 travel 1hand 5m",
        "land 19:04:59 tt 3u 6m",
        # "and N more", minutes in words after the hours
        "land 19:04:59 tt 3 hrs 6 mins and 8 more", "billy sent 15:58:51 tt an hour thirty",
        "billy land 19:04:59 tt two hours fifteen", "billy land 19:04:59 tt an hour ten",
        "billy land 19:04:59 tt two hours and ten", "billy land 19:04:59 tt 2h fifteen", "billy land 19:04:59 tt 2h forty five",
        # H:MM with an hours marker (was read as M:SS)
        "land 19:04:59 travel 3:06 (hrs)", "land 19:04:59 travel 3:06 (hours)", "land 19:04:59 travel 3:06u",
        "land 19:04:59 travel 3:06 hrsss", "land 19:04:59 travel 3:06 horus", "land 19:04:59 travel 3:06 jrs",
        "land 19:04:59 travel 3:06 saat", "land 19:04:59 travel 3:06 часа", "land 19:04:59 travel 3:06 ч",
        "land 19:04:59 travel 3:06 óra", "land 19:04:59 travel 3:06 klst", "land 19:04:59 travel 3:06 in hours",
        "land 19:04:59 tt 3:06 [hours]", "land 19:04:59 tt 3:06 {h}",
        # a stray digit glued to a time
        "land 19:04:59 tt 3|06:08", "palace must be done 10:00:00, bt 1:00.00", "land 19:04:59 travel 3:06m08s",
        "land 19:04:59,5 travel 3:06:08", "land 19:04:59 2 travel 3:06:08", "land 19:04:59 59 travel 3:06:08",
        "land 19:04:59 tt 3:06:08 9 pls",
        # a comma-separated list row whose time can't be read (was dropped)
        "land 19:04:59 tts: A12 3:06:08, B07 2;10;15, C03 1:05:33", "land 19:04:59, A 3:06:08, B 2 10 15, C 1:05:33",
        "land 19:04:59, A 3:06:08, B 21015, C 1:05:33",
        # another day or another time zone
        "land 19:04:59 on the 5th tt 3:06:08", "land 5th 19:04:59 tt 3:06:08", "land 5.12 at 19:04:59 tt 3:06:08",
        "land 19:04:59 on 5.12, tt 3:06:08", "land 19:04:59 next day tt 3:06:08", "land 19:04:59 (5/12), tt 3:06:08",
        "land 14:04:59 NY time tt 3:06:08", "land 19:04:59 eastern tt 3:06:08", "land 19:04:59GMT travel 3:06:08",
        "land 19:04:59UTC travel 3:06:08", "land 19:04:59z travel 3:06:08",
        # corrections
        "land 19:04:59 tt 3:06:08 correction: tt 3:06:10", "land 19:04:59 tt 3:06:08 actually 3:06:10",
        "land 19:04:59 tt 3:06:08 nvm 3:06:09", "land 19:04:59 tt 3:06:08 wait 3:06:09",
        "land 19:04:59 tt 3:06:08 should be 3:06:09", "land 19:04:59 tt 3:06:08 make that 3:06:09",
        "land 19:04:59 tt 3:06:08 no 3:06:09", "land 19:04:59 tt 3:06:08 (3:06:09)",
        "land 19:04:59 travel not 3:06:08 but 3:06:09",
        # offsets and arithmetic
        "land 19:04:59 + en sekund tt 3:06:08", "land 19:04:59\nnuke 3:06:08\nchiefs 3:06:08 (sec later)",
        "land 19:04:59 tt 3:06:08 spaced by a second", "land 19:04:59 tt 3:06:08, need 3 waves spaced one sec",
        "land 19:04:59 tt 3:06:08 waves spaced a sec", "land 19:04:59 tt 3:06:08 + one", "land 19:04:59 tt 3:06:08 one more sec",
        "land 19:04:59 tt 3:06:08 2x faster", "land 19:04:59 tt 3:06:08 on x1",
        "land 19:04:59 tt 3:06:08 without TS (i have TS 10)",
        "travel 3:06:08 (+0:00:01) land 19:04:59", "land 19:04:59 travel 3:06:08 & 0:00:01",
        "land 19:04:59 travel 3:06:08 and 0:00:01", "land 19:04:59 travel 3:06:08, 0:00:01",
        # several levels of a building: the build times add up
        "palace must be done 19:04:59 bt 2x 1:05:03", "wall 2 levels, bt 1:05:03 each, done by 19:04:59",
        "wall needs 2 lvls each 1:05:03 finish 19:04:59", "finish 19:04:59 bt 1:05:03 and 1:12:40 (2 levels)",
        # countdowns
        "land 19:04:59, attack 2h 10m out, tt 1h 5m", "land 19:04:59, nuke still 2h 10m out, tt 1h 5m",
        "land 19:04:59 tt 1h 5m, he sent 2h 10m ago", "land 19:04:59, attack 2:10:00 out, tt 1:05:00",
        "land 19:04:59 tt 1:05:00, he sent 2:10:00 ago", "billy lands 02:14:33 hrs from now tt 1:05:00",
        "billy lands 02:14:33 h from now tt 1:05:00", "billy lands 02:14:33 hrs to go tt 1:05:00",
        "billy lands 02:14:33 hrs till impact tt 1:05:00", "land 19:04:59 cd: 2:00:00 tt 3:06:08",
        # a single-digit-hour landing from the incoming list: the rally point's countdown, or a clock time?
        "incoming 2:14:33, my tt 1:05:00", "attack incoming 2:14:33 tt 1:05:00", "lands 2:14:33, tt 1:05:00",
        "hits 2:14:33 tt 1:05:00",
        # one duration, or several? (merged villages, a part split off, a sentence break, plural cues)
        "land 19:04:59 tts: 2h & 45m & 30m", "land 19:04:59, tts 2h, 30m", "land 19:04:59, tts 45m, 30s",
        "land 19:04:59 travel 1h an 5m", "billy sent 15:58:51 tt an hour and a half and 10 minutes",
        "billy land 19:04:59 tt 2 hours and a quarter and 3 min", "billy land 19:04:59 tt 1h 30m and 10m",
        "billy land 19:04:59 my two vills: 2h, 45m", "billy land 19:04:59, the off takes 3h. 30m for the scouts",
        "billy land 19:04:59 tts 1h, 30m", "billy land 19:04:59 both vills: 1h, 30m",
        "billy land 19:04:59 1h and 30m respectively", "billy land 19:04:59 1h, 30m each",
        "billy land 19:04:59 2 villages 1h and 30m", "land 19:04:59 tt 2h 2h", "land 19:04:59 tt 2 hrs. 2 hrs.",
        "land 19:04:59 travel 3:06 3:06:08", "land 19:04:59 travel 1h 3:06:08",
        # a duration in words next to another duration: a remark or a row?
        "billy land 19:04:59 tt 3:06:08, i need an hour", "billy land 19:04:59, he is an hour away, my tt 3:06:08",
        "billy land 19:04:59 tt 3:06:08, afk for an hour", "billy land 19:04:59 tt 3:06:08 for an hour",
        "billy land 19:04:59 tt 3:06:08, half an hour to prepare", "billy land 19:04:59 tt 3:06:08, the op lasts two hours",
        "billy sent 15:58:51, i need an hour, tt 3:06:08",
        # vague, a range, or a typo
        "land 19:04:59 travel 2 hours and a few minutes", "land 19:04:59 travel 3:06 hours+",
        "billy land 19:04:59 tt 1h 90m", "billy land 19:04:59 tt 3h99", "billy land 19:04:59 tt 3h 66m 8s",
        "billy land 19:04:59 tt 2 or 3 hours", "billy land 19:04:59 tt 2-3 hours", "billy land 19:04:59 tt two or three hours",
        "billy land 19:04:59 tt an hour or two", "billy land 19:04:59 tt less than an hour", "billy land 19:04:59 tt 1h+",
        # found while checking the sweep: a countdown after "hits in about", a date first, "real time" after a clock
        "land 19:04:59, it hits in about 2h 10m, tt 1h 5m", "01/12 attack hits 19:04:59 travel 3:06:08",
        "land 20:04:59 real time tt 3:06:08", "land 19:04:59 travel 3:06:08 (3:06:09 w/ hero)",
    ],
)
def test_round5_review_asks(msg):
    assert run(msg)[0] == "ask"


@pytest.mark.parametrize(
    "msg, want",
    [
        ("15:58:51 + ~3:06:08", ("land", "19:04:59")),  # "~" is filler: the send time plus the travel
        ("15:58:51 \\+ 3:06:08", ("land", "19:04:59")),  # a Discord-escaped plus
        # a keyword or a label glued to a travel time (was read as M:SS, hours wrong)
        ("billy lands 19:04:59 tt3:06:08", ("send", "15:58:51")),
        ("land 19:04:59 travel3:06:08", ("send", "15:58:51")),
        ("land 19:04:59 TT3:06:08", ("send", "15:58:51")),
        ("land 19:04:59 takes3:06:08", ("send", "15:58:51")),
        ("land 19:04:59 cap3:06:08", ("send", "15:58:51")),
        ("land 19:04:59 my tt3:06:08 pls", ("send", "15:58:51")),
        ("land 19:04:59 tt1:05:33", ("send", "17:59:26")),
        ("land 19:04:59 travel2:14:33", ("send", "16:50:26")),
        ("finish 19:04:59 bt1:20:00", ("send", "17:44:59")),
        ("sent at 15:58:51 tt3:06:08", ("land", "19:04:59")),
        ("land 19:04:59\nKvis2:10:15\nHammer1:05:33", ("list", {"Kvis": "16:54:44", "Hammer": "17:59:26"})),
        ("hit 19:04:59 tt45:12", ("send", "18:19:47")),
        ("land 19:04:59 tt9:05", ("send", "18:55:54")),
        # words that start like a month, village names with a number
        ("land 19:04:59, maybe 2 waves, tt 3:06:08", ("send", "15:58:51")),
        ("send 4 decoys landing 19:04:59 tt 3:06:08", ("send", "15:58:51")),
        ("may 2 of you send def? land 19:04:59 tt 2:14:33", ("send", "16:50:26")),
        ("land 19:04:59\nMarcus 1 3:06:08\nMarcus 2 2:10:15", ("list", {"Marcus 1": "15:58:51", "Marcus 2": "16:54:44"})),
        ("land 19:04:59 def from Decimus 1, tt 3:06:08", ("send", "15:58:51")),
        ("billy land 19:04:59\nMaybe 2 3:06:08\nDecoy 2 2:10:15", ("list", {"Maybe 2": "15:58:51", "Decoy 2": "16:54:44"})),
        # a count after a dash, a plus, "with" or "and"
        ("land 19:04:59 tt 3:06:08 - 3 nukes", ("send", "15:58:51")),
        ("enemy 19:04:59 - 4 waves, my def tt 2:14:33", ("send", "16:50:26")),
        ("land 19:04:59 tt 3:06:08 + 2 fakes", ("send", "15:58:51")),
        ("land 22:00:00\nBob 3:06:08 - 2 nukes\nAl 2:10:15 - 1 chief", ("list", {"Bob 2 nukes": "18:53:52", "Al 1 chief": "19:49:45"})),
        ("land 22:00:00\nBob 3:06:08 / 2 nukes\nAl 2:10:15 / 1 chief", ("list", {"Bob 2 nukes": "18:53:52", "Al 1 chief": "19:49:45"})),
        ("land 19:04:59 travel 3:06:08 with 20 cats", ("send", "15:58:51")),
        ("land 19:04:59 tt 3:06:08 and 2 others", ("send", "15:58:51")),
        ("land 19:04:59 tt 2h 30m 15s with 20 cats", ("send", "16:34:44")),
        ("land 19:04:59 with 2 or 3 nukes, maybe 4, tt 3:06:08", ("send", "15:58:51")),
        # remarks with "in <duration>"
        ("attack lands 19:04:59, thats in 9h, my tt 3:06:08", ("send", "15:58:51")),
        ("land 19:04:59 tt 3:06:08, i have to leave in 20 min", ("send", "15:58:51")),
        ("land 19:04:59 tt 3:06:08, dinner in 30 min", ("send", "15:58:51")),
        # "my time" is my travel time, not a time zone; "thanks for your time" is chat
        ("land 19:04:59, my time 3:06:08", ("send", "15:58:51")),
        ("land 19:04:59 my time from cap 2:14:33", ("send", "16:50:26")),
        ("enemy hits 19:04:59, our time is 2:14:33", ("send", "16:50:26")),
        ("billy land 19:04:59 tt 3:06:08, thanks for your time", ("send", "15:58:51")),
        ("billy land 19:04:59 tt 3:06:08 its my time to shine", ("send", "15:58:51")),
        ("billy land 19:04:59 tt 3:06:08 from the local cap", ("send", "15:58:51")),
        # MY travel to him (not his travel)
        ("land 19:04:59, my tt to their cap is 3:06:08", ("send", "15:58:51")),
        ("land 19:04:59, i'm 3:06:08 away from him", ("send", "15:58:51")),
        ("his chiefs land 19:04:59, my def is 2:14:33 away from them", ("send", "16:50:26")),
        ("land 19:04:59 my tt is 3:06:08 from him", ("send", "15:58:51")),
        ("billy guys incoming 19:04:59 on <@123456> 45|-112, 3 waves, im 3:06:08 out", ("send", "15:58:51")),
        # the server speed, fractions of a count, row numbers, chatter lines, emoticons
        ("land 19:04:59 tt 3:06:08 x3 server", ("send", "15:58:51")),
        ("land 19:04:59 x3 tt 3:06:08", ("send", "15:58:51")),
        ("land 19:04:59 wave 1/4 tt 3:06:08", ("send", "15:58:51")),
        ("land 19:04:59 tt 3:06:08, 2/3 of my def", ("send", "15:58:51")),
        ("land 19:04:59 tt 3:06:08 lol 10/10", ("send", "15:58:51")),
        ("land 19:04:59, 1. 3:06:08 2. 2:10:15", ("list", {"1": "15:58:51", "2": "16:54:44"})),
        ("land 19:04:59\ntt 3:06:08\n(20 cats)", ("send", "15:58:51")),
        ("land 19:04:59\ncap 3:06:08\nv2 2:10:15\ngl 2 all", ("list", {"cap": "15:58:51", "v2": "16:54:44"})),
        ("land 19:04:59 tt 3:06:08 :3", ("send", "15:58:51")),
        ("billy land 19:04:59\nA 3:06:08\nB 2:10:15\nsending 500 def from each", ("list", {"A": "15:58:51", "B": "16:54:44"})),
        ("billy land 19:04:59\nA 3:06:08\nB 2:10:15\n100,000 def", ("list", {"A": "15:58:51", "B": "16:54:44"})),
        ("billy land 19:04:59\nA 3:06:08\nB 2:10:15\n<3", ("list", {"A": "15:58:51", "B": "16:54:44"})),
        # labels that look like a zone or a weekday, an underscore in a label
        ("billy land 19:04:59\nEst 3:06:08\nPT 2:10:15", ("list", {"Est": "15:58:51", "PT": "16:54:44"})),
        ("billy land 19:04:59\nMon 3:06:08\nTue 2:10:15", ("list", {"Mon": "15:58:51", "Tue": "16:54:44"})),
        ("billy land 19:04:59\nA 3:06:08 sun\nB 2:10:15", ("list", {"A sun": "15:58:51", "B": "16:54:44"})),
        ("land 19:04:59\nDT_01 3:06:08\nDT_02 2:10:15", ("list", {"DT_01": "15:58:51", "DT_02": "16:54:44"})),
        # word fractions of an hour, parts of one duration
        ("billy sent 15:58:51 tt three quarters of an hour", ("land", "16:43:51")),
        ("billy sent 15:58:51 tt half of an hour", ("land", "16:28:51")),
        ("billy sent 15:58:51 tt three-quarters of an hour", ("land", "16:43:51")),
        ("billy sent 15:58:51 tt an hour and three quarters", ("land", "17:43:51")),
        ("billy land 19:04:59 travel 2h, 30m", ("send", "16:34:59")),
        ("billy land 19:04:59 travel 2h and 30m", ("send", "16:34:59")),
        ("land 19:04:59 travel 2h. 30m. 15s.", ("send", "16:34:44")),
        ("billy land 19:04:59 tt 3.00h 6m", ("send", "15:58:59")),  # 3.00 h is 3 h either way
        ("land 19:04:59 tt 2h 30m, 1h 5m", ("list", {"#1": "16:34:59", "#2": "17:59:59"})),
        # a level NUMBER is not several levels; a building can take under a minute
        ("wall lvl 20 bt 1:05:03 done by 19:04:59", ("send", "17:59:56")),
        ("started 23:59:00, palace 0:13:50, wall 0:00:30", ("list", {"wall": "23:59:30", "palace": "00:12:50"})),
        # "land" + a single-digit hour is a clock (only the incoming list's words ask)
        ("land 2:14:33, tt 1:05:00", ("send", "01:09:33")),
        # found while checking the sweep: these answered before and still do
        ("2 hrs. 30 min travel, land 19:04:59", ("send", "16:34:59")),
        ("land 19:04:59\nA1:2h30m\nA2: 1h45m", ("list", {"A1": "16:34:59", "A2": "17:19:59"})),
        ("land 19:04:59 tts 3h 2h 1h", ("list", {"#1": "16:04:59", "#2": "17:04:59", "#3": "18:04:59"})),
        ("land 19:04:59\nvillage 01 - 2h30m\nvillage 02 - 1h45m10s",
         ("list", {"01": "16:34:59", "02": "17:19:49"})),
        ("land 19:04:59 travel 3:06:08 in real time", ("send", "15:58:51")),
        ("billy 1.12 land 19:04:59 tt 3:06:08", ("send", "15:58:51")),
    ],
)
def test_round5_review_answers(msg, want):
    assert run(msg) == want


def test_round5_review_the_decimal_ask_keeps_the_other_parts():
    kind, text = run("billy land 19:04:59 tt 3h 6.50m")
    assert kind == "ask" and "`3:06:50`" in text and "`3:06:30`" in text


def test_round5_review_a_glued_bt_is_a_build_time():
    assert answer(understand("finish 19:04:59 bt1:20:00")).startswith("Start building at exactly:\n# **17:44:59**")


def test_round5_review_a_village_row_said_with_in_is_never_dropped():
    # "can do it in 45m" is the other village's travel time: a list, or an ask, never one send
    assert run("land 19:04:59 tt 1h 5m, my other vill can do it in 45m")[0] in ("ask", "list")


def test_round5_review_a_weekday_or_zone_next_to_the_clock_still_asks():
    for msg in ["land sat 19:04:59 tt 3:06:08", "land 19:04:59 sat tt 3:06:08", "land 19:04:59 my time tt 3:06:08",
                "land 19:04:59 (my time) tt 3:06:08"]:
        assert run(msg)[0] == "ask", msg


def test_round5_review_sum_gap_cannot_backtrack():
    import time

    from billy.understand import _SUM_GAP_RE

    for gap in [" +" + "  my  " * 340 + "?", " + " + "tt  " * 500 + "z", " + (" + " the " * 400 + ")) x"]:
        t = time.perf_counter()
        assert _SUM_GAP_RE.fullmatch(gap) is None
        assert time.perf_counter() - t < 0.05
    t = time.perf_counter()
    for msg in ["billy sent 15:58:51 +" + "      my" * 7 + "      ? 3:06:08", "land 19:04:59 + " + "tt  " * 14 + "z 3:06:08",
                "land 19:04:59 tt " + "2h:" * 580 + "30m", "land 19:04:59 tt " + "2 hrs. " * 250]:
        try:
            understand(msg[:1800])
        except NotUnderstood:
            pass
    assert time.perf_counter() - t < 2


@pytest.mark.parametrize(
    "msg",
    [
        "billy lands 19:04:59 tt3:06:08",
        "billy sent 15:58:51 tt three quarters of an hour",
        "land 19:04:59 travel 2h. 30m. 15s.",
        "land 19:04:59\nDT_01 3:06:08\nDT_02 2:10:15",
        "land 19:04:59 tt 2h 30m, 1h 5m",
    ],
)
def test_round5_review_time_tokens_are_the_ones_understand_uses(msg):
    from billy.understand import time_tokens

    _, tokens = time_tokens(msg)
    req = understand(msg)
    used = [t for t in (req.target, req.sent, req.his_return) if t] + [d for _, d in req.durations]
    assert sorted(t.text for t in tokens) == sorted(used)


# --- round 5 extra review: three more reviewers on the round 5 fixes (diff, blind, context) ------------------

@pytest.mark.parametrize(
    "msg, want",
    [
        # diff C1: a keyword glued to H:MM + h is hours and minutes (not "30 h")
        ("land 19:04:59 tt2:30h", ("send", "16:34:59")),
        ("land 19:04:59 takes2:15h", ("send", "16:49:59")),
        ("land 19:04:59 TT1:45h", ("send", "17:19:59")),
        ("land 19:04:59 tt2:30 hours", ("send", "16:34:59")),
        ("sent 15:58:51 tt2:30h", ("land", "18:28:51")),
        # diff C2: a label glued to "digits:minutes" keeps its number (v2, A12)
        ("land 19:04:59 v2:45m", ("send", "18:19:59")),
        ("land 19:04:59, A12:45m, B07:30m", ("list", {"A12": "18:19:59", "B07": "18:34:59"})),
        ("land 19:04:59\nKvis2:10:15\nHammer1:05:33", ("list", {"Kvis": "16:54:44", "Hammer": "17:59:26"})),
        # diff C3: a count after a time still answers
        ("land 19:04:59 tt 3:06:08 - 3 nukes", ("send", "15:58:51")),
        ("land 19:04:59 tt 3:06:08 + 2 fakes", ("send", "15:58:51")),
        ("land 19:04:59 tt 3:06:08 with 20 cats", ("send", "15:58:51")),
        ("land 19:04:59 + 2 more nukes, tt 3:06:08", ("send", "15:58:51")),
        ("land 19:04:59 tt 2:14:33 and 3 more after", ("send", "16:50:26")),
        # diff C4 / m3: "x 3" on the landing clock is three waves
        ("land 19:04:59 x 3 tt 3:06:08", ("send", "15:58:51")),
        # diff C8: words after a row's time don't replace its label
        ("land 19:04:59\nA12 3:06:08\nB07 2:10:15 in the same second", ("list", {"A12": "15:58:51", "B07": "16:54:44"})),
        ("land 19:04:59\nA12 3:06:08\nB07 2:10:15 at the latest", ("list", {"A12": "15:58:51", "B07": "16:54:44"})),
        ("land 19:04:59\nA12 3:06:08 (20 cats)\nB07 2:10:15", ("list", {"A12": "15:58:51", "B07": "16:54:44"})),
        ("land 19:04:59\nAnn - 3:06:08 (spears)\nBen - 2:14:33 (praets)", ("list", {"Ann": "15:58:51", "Ben": "16:50:26"})),
        ("land 19:04:59\nAnn 3:06:08 from cap\nBen 2:14:33 from ww", ("list", {"Ann": "15:58:51", "Ben": "16:50:26"})),
        ("land 19:04:59\nBob 3:06:08 - 2 nukes\nAnn 2:10:15 - 1 nuke",
         ("list", {"Bob 2 nukes": "15:58:51", "Ann 1 nuke": "16:54:44"})),
        # (a bare "wait" or "sorry" in a remark is no correction)
        ("land 19:04:59\nA12 3:06:08\nB07 2:10:15\nwait for my signal", ("list", {"A12": "15:58:51", "B07": "16:54:44"})),
        ("land 19:04:59, A12 3:06:08, B07 2:10:15 sorry for the late ask",
         ("list", {"A12": "15:58:51", "B07": "16:54:44"})),
        # diff M1: a '+' that describes the wave
        ("land 19:04:59 (nuke + chiefs), tt 3:06:08", ("send", "15:58:51")),
        ("hits 19:04:59 off+chiefs, my tt 3:06:08", ("send", "15:58:51")),
        ("land 19:04:59, def + hero, tt 3:06:08", ("send", "15:58:51")),
        ("land 19:04:59 + hero tt 3:06:08", ("send", "15:58:51")),
        ("land 19:04:59 + 2 fakes, tt 3:06:08", ("send", "15:58:51")),
        ("19:04:59 land + my tt 3:06:08", ("send", "15:58:51")),
        ("sent 15:58:51 + hero, tt 3:06:08", ("land", "19:04:59")),
        ("15:58:51 + 3:06:08", ("land", "19:04:59")),
        # diff M2: the server speed is a remark
        ("3x speed, land 19:04:59 tt 3:06:08", ("send", "15:58:51")),
        ("land 19:04:59 tt 3:06:08 on a 3x speed server", ("send", "15:58:51")),
        # diff M3: a plural somewhere else doesn't split "2h and 30m"
        ("land 19:04:59, 4 waves, travel 2h and 30m", ("send", "16:34:59")),
        ("both nukes land 19:04:59, tt 2 hours, 30 minutes", ("send", "16:34:59")),
        ("my 2 accounts: land 19:04:59 travel 1h and 45m", ("send", "17:19:59")),
        # diff M4: a dot-joined unit duration with chat after it
        ("land 19:04:59 tt 2 hrs. 30 mins", ("send", "16:34:59")),
        ("land 19:04:59 tt 2 hrs. 30 mins pls", ("send", "16:34:59")),
        # diff M5: one-line numbered lists
        ("land 19:04:59 tts 1. 3:06:08 2. 2:10:15", ("list", {"1": "15:58:51", "2": "16:54:44"})),
        ("land 19:04:59: 1. 3:06:08 2. 2:10:15", ("list", {"1": "15:58:51", "2": "16:54:44"})),
        # diff M6: a count after a travel time
        ("land 19:04:59 travel 2h 30m, 4 waves", ("send", "16:34:59")),
        ("follow home: he hits 16:41:06 his return 9:05 my travel 7:29, 2 nukes", ("send", "16:42:42")),
        # diff M7: underscore labels with one digit
        ("land 19:04:59\nDT_1 3:06:08\nDT_2 2:10:15", ("list", {"DT_1": "15:58:51", "DT_2": "16:54:44"})),
        ("land 19:04:59\nv_1 3:06:08\nv_2 2:10:15", ("list", {"v_1": "15:58:51", "v_2": "16:54:44"})),
        ("land 19:04:59\nA_12 3:06:08\ncap_2 2:10:15", ("list", {"A_12": "15:58:51", "cap_2": "16:54:44"})),
        # diff M8: unit durations glued to the keyword
        ("land 19:04:59 tt2h30m", ("send", "16:34:59")),
        ("land 19:04:59 tt3h6m8s", ("send", "15:58:51")),
        ("land 19:04:59 travel2h30", ("send", "16:34:59")),
        ("finish 19:04:59 bt2h30m", ("send", "16:34:59")),
        # diff m1: chat words after an M:SS time
        ("follow home: he hits 16:41:06 his return 9:05 my travel 7:29 hf", ("send", "16:42:42")),
        ("follow home: he hits 16:41:06 his return 9:05 my travel 7:29 hurry", ("send", "16:42:42")),
        ("follow home: he hits 16:41:06 his return 9:05 my travel 7:29 hehe", ("send", "16:42:42")),
        # diff m2: compass villages
        ("land 19:04:59 West 3:06:08 East 2:10:15", ("list", {"West": "15:58:51", "East": "16:54:44"})),
        ("land 19:04:59\nCentral 3:06:08\nNorth 2:10:15", ("list", {"Central": "15:58:51", "North": "16:54:44"})),
        # diff m3
        ("palace finish 19:04:59, bt 1:20:00, 1 level", ("send", "17:44:59")),
        ("each time: wall done 19:04:59 bt 1:20:00", ("send", "17:44:59")),
        ("wave 1/4 19:04:59 tt 3:06:08", ("send", "15:58:51")),
        ("land 19:04:59 tt 3:06:08 - 3/4 of my def", ("send", "15:58:51")),
        ("land 19:04:59 tt 3:06:08, 10/10 would send again", ("send", "15:58:51")),
        # blind C2: a real follow-home still answers
        ("he lands 19:04:59, return 3:06:08, my tt 2:14:33", ("send", "19:56:34")),
        ("16:41:06 9:05 7:29 follow", ("send", "16:42:42")),
        # blind N1: the same landing second written twice
        ("nuke 19:04:59, chiefs 19:04:59, tt 2:14:33", ("send", "16:50:26")),
        ("he has nuke 19:04:59 and chiefs 19:04:59, my tt 2:14:33", ("send", "16:50:26")),
        ("incoming:\n19:04:59 attack\n19:04:59 attack\n19:04:59 attack\nmy tt 2:14:33", ("send", "16:50:26")),
        ("wall finish 19:04:59 bt 0:45:12, residence finish 19:04:59 bt 1:00:00",
         ("list", {"#1": "18:19:47", "#2": "18:04:59"})),
        ("nuke lands 19:04:59, chiefs land 19:04:59, my def tt 2:14:33 and 3:06:08",
         ("list", {"#1": "16:50:26", "#2": "15:58:51"})),
        # blind N2: a dash between the keyword and the time
        ("Land - 19:04:59 Travel - 2:14:33", ("send", "16:50:26")),
        ("land 19:04:59 tt - 2:14:33", ("send", "16:50:26")),
        ("land - 19:04:59, tt - 2:14:33", ("send", "16:50:26")),
        # blind N3: "i send X ... when it lands" without '?' or "does"
        ("if i send 15:58:51 with tt 3:06:08 when it lands", ("land", "19:04:59")),
        ("will send 16:50:26, travel 2:14:33, what time it arrives", ("land", "19:04:59")),
        ("i send 16:50:26 tt 2:14:33 what time it lands", ("land", "19:04:59")),
        ("need def there when it lands 19:04:59 tt 3:06:08", ("send", "15:58:51")),
        # blind N4: "send time for" / "def at" a travel time next to the landing clock
        ("wave lands 19:04:59 send time for 2:14:33?", ("send", "16:50:26")),
        ("land 19:04:59, what is the send time for 2:14:33", ("send", "16:50:26")),
        ("chief train lands 19:04:59, I have def at 3:06:08 and 2:14:33 and 0:33:33",
         ("list", {"#1": "15:58:51", "#2": "16:50:26", "#3": "18:31:26"})),
        ("land 19:04:59, my def is at 3:06:08", ("send", "15:58:51")),
        # blind N5 / context M1: "send <count or troops>" after the travel time or the landing
        ("land 19:04:59 tt 2:14:33 send 300 praets", ("send", "16:50:26")),
        ("land 19:04:59 tt 2:14:33 send asap", ("send", "16:50:26")),
        ("land 19:04:59 send 500 def tt 3:06:08", ("send", "15:58:51")),
        ("hit 19:04:59 send 3 waves tt 3:06:08", ("send", "15:58:51")),
        # blind N6
        ("defend 19:04:59 tt 2:14:33", ("send", "16:50:26")),
        ("defend 14:59:59 tt 0:00:59", ("send", "14:59:00")),
        # context C1 / C2 / C3 / C4 / C7: what must still answer
        ("my def must land 19:04:59 tt 3:06:08", ("send", "15:58:51")),
        ("my scouts must land 19:04:59, tt 3:06:08", ("send", "15:58:51")),
        ("hit 19:04:59: nuke 3:06:08, my chiefs 2:10:15", ("list", {"nuke": "15:58:51", "chiefs": "16:54:44"})),
        ("follow home: he hits 16:41:06, his return 9:05, my travel 7:29", ("send", "16:42:42")),
        ("15:58:51 send tt 3:06:08", ("land", "19:04:59")),
        ("def must land at exactly 19:04:59 tt 3:06:08", ("send", "15:58:51")),
        # context M2: coordinates as Travian copies them (bidi marks, U+2212 minus)
        ("land 19:04:59 at (‭‭12‬‬|‭‭−34‬‬) tt 3:06:08", ("send", "15:58:51")),
        # context N1: a build list on its own is still a build list
        ("finish 19:04:59, palace bt 1:20:00, wall bt 0:45:00", ("list", {"palace": "17:44:59", "wall": "18:19:59"})),
    ],
)
def test_round5_extra_review_answers(msg, want):
    assert run(msg) == want


@pytest.mark.parametrize(
    "msg, says",
    [
        # diff C1 / C2: a label glued to a time Billy can't split for sure
        ("land 19:04:59 v2:30h", "where the name ends"),
        ("land 19:04:59\nv1:45:00/v2:30:00", "where the name ends"),
        ("land 19:04:59\nv1:45:00\nv2:30:00", "where the name ends"),
        ("land 19:04:59 v2:45", "where the name ends"),
        ("land 19:04:59 A12:45", "where the name ends"),
        # diff C3: "N word" offsets after +, -, and, with
        ("land 19:04:59 - 1 earlier, tt 3:06:08", "add or take off seconds"),
        ("land 19:04:59 + 1 later, tt 3:06:08", "add or take off seconds"),
        ("land 19:04:59 + 1 more, tt 3:06:08", "add or take off seconds"),
        ("land 19:04:59 + 1 tick, tt 3:06:08", "add or take off seconds"),
        ("land 19:04:59 and 2 later, tt 3:06:08", "add or take off seconds"),
        ("land 19:04:59 with 1 delay, tt 3:06:08", "`19:04:59 with 1`"),
        ("land 19:04:59 + 1 secound, tt 3:06:08", "add or take off seconds"),
        ("land 19:04:59 tt 3:06:08 + 1 extra", "add or take off seconds"),
        ("finish 19:04:59 bt 1:20:00 + 1 extra", "add or take off seconds"),
        ("sent 15:58:51 + 1 later tt 3:06:08", "add or take off seconds"),
        ("land 19:04:59 tt 3:06:08 and 1 more", "`3:06:08 and 1`"),
        # diff C4: multipliers on two-digit-hour travel times
        ("land 19:04:59 tt 03:06:08 x2", "multiply"),
        ("land 19:04:59 travel 01:33:04 times 2", "multiply"),
        ("land 19:04:59 travel 01:33:04 multiplied by 2", "multiply"),
        ("land 19:04:59 travel 01:33:04 x1.5", "multiply"),
        ("land 19:04:59 travel 01:33:04 ×2", "multiply"),
        ("land 19:04:59 tt 09:18:24 divided by 3", "multiply"),
        ("finish 19:04:59 bt 01:05:03 x2", "multiply"),
        # diff C5: a row with a misspelled unit is never dropped
        ("land 19:04:59\nA 3:06:08\nB 2:10:15\nC03 90 minuts", "`C03 90 minuts`"),
        ("land 19:04:59\nA12 3:06:08\nB07 45 mintues", "`B07 45 mintues`"),
        ("land 19:04:59, A12 3:06:08, B07 2 hourz", "`B07 2 hourz`"),
        ("land 19:04:59\nA12 3:06:08\nB07 2:10:15\nC03 tt 65 minuts", "C03"),
        ("land 19:04:59\nA12 3:06:08\nB07 2:10:15\nC03 21015 ok", "C03"),
        # diff C6: dates and weekdays anywhere
        ("op 05/12 land 19:04:59 tt 3:06:08", "can't place `05/12`"),
        ("for 05/12: land 19:04:59 tt 3:06:08", "can't place `05/12`"),
        ("op 5/12 land 19:04:59 tt 3:06:08", "can't place `5/12`"),
        ("12/05 op land 19:04:59 tt 3:06:08", "can't place `12/05`"),
        ("op 05.12: land 19:04:59 tt 3:06:08", "can't place `05.12`"),
        ("op sat: land 19:04:59 tt 3:06:08", "can't place"),
        ("op on saturday: land 19:04:59 tt 3:06:08", "can't place"),
        # diff C8: a retracted row
        ("land 19:04:59\nA12 3:06:08\nno wait B07 2:10:15", "correction"),
        ("land 19:04:59\nA12 3:06:08\nB07 2:10:15 no wait B07 2:10:16", "correction"),  # on the same line
        ("land 19:04:59\nA12 3:06:08 oops\nB07 2:10:15", "correction"),
        # diff M1: other words next to the '+'
        ("15:58:51 + about 3:06:08", "when you send, or when it must land"),
        # diff M2: a speed that isn't the server's
        ("land 19:04:59 tt 3:06:08 1x speed", "rally point"),
        # diff M4: a dot-joined duration followed by a count or "for"
        ("land 19:04:59 tt 2 hrs. 30 mins for my def", "one travel/build time or several"),
        # diff M5: numbering only before whole H:MM:SS times
        ("land 19:04:59 tts 1. 3:06 2. 2:10", "`1. 3:06`"),
        # diff M6: two villages, one time?
        ("land 19:04:59 travel 2h30, 2 vills", "`2h30, 2`"),
        # diff M8 (the rejected part): a glued two-digit-hour build time stays an ask, like "tt13:06:08"
        ("finish 19:04:59 bt12:00:00", "finish time or a build time"),
        # diff m1: misspelled hour words still ask
        ("land 19:04:59 tt 3:06 hrsss", "hours and minutes"),
        ("land 19:04:59 tt 3:06 hs", "hours and minutes"),
        ("land 19:04:59 travel 3:06 hod", "hours and minutes"),
        # diff m2: a real zone still asks
        ("land 19:04:59 CET tt 3:06:08", "server time"),
        # diff m3: more than one level still asks
        ("palace finish 19:04:59, bt 1:20:00, 2 levels", "more than one level"),
        ("wall needs 2 lvls each 1:05:03 finish 19:04:59", "more than one level"),
        # blind C1: remarks with a unit duration
        ("land 19:04:59 tt 3:06:08 need 5 min to get online", "`5 min`"),
        ("land 19:04:59 tt 2:14:33 (took me 10 min to calc lol)", "`10 min`"),
        ("land 19:04:59 tt 3:06:08, i need 1h", "`1h`"),
        ("land 19:04:59 tt 3:06:08 i'm online for 2h", "`2h`"),
        ("land 19:04:59 tt 3:06:08 hero takes 10 min longer", "`10 min`"),
        ("sent 15:58:51 tt 3:06:08 took me 10 min to calc", "`10 min`"),
        ("wall finish 19:04:59 bt 0:45:12 took me 10 min to calc", "`10 min`"),
        ("land 19:04:59\ncap 3:06:08\nww 2:14:33\nneed 5 min to get online", "`5 min`"),
        # blind C2: return words as labels, or MY return
        ("land 19:04:59\nReturn 3:06:08\nStay 2:14:33", "HIS return"),
        ("land 19:04:59\ncap 3:06:08\nreturn 2:14:33", "HIS return"),
        ("land 19:04:59, tt 3:06:08, my return 2:14:33", "Whose troops"),
        # blind N1 / N4: two different landings still ask
        ("nuke 19:04:59, chiefs 19:05:00, tt 2:14:33", "more than one landing"),
        ("land 19:04:59, def at 20:15:00 tt 3:06:08", "more than one landing"),
        ("wave 1 lands 19:04:59, wave 2 at 9:05:00", "more than one landing"),
        # blind M2: asks that point at the right thing
        ("land 19:04:59 tt 2:14:33 or 2:15:00", "`2:14:33 or 2:15:00`"),
        ("land 19:04:59 tt ?", "I need the travel time too"),
        ("land 19:04:59 tt 2:14:33 remind me 5 min before", "reminder"),
        # context C1: the seed (other troops' landing or send time)
        ("my scouts land 15:58:51, then I send def tt 3:06:08", "scouts"),
        ("my scouts land 15:58:51, my def tt 3:06:08", "scouts"),
        ("my scouts left 15:58:51, def tt 3:06:08", "scouts"),
        # context C2: HIS travel time
        ("his chiefs take 2:00:00, they land 19:04:59", "HIS"),
        ("land 19:04:59, my tt 3:06:08, his chiefs take 2:00:00", "HIS"),
        ("incoming 19:04:59, travel 2:10:15, my tt 3:06:08", "HIS"),
        ("his chiefs land 19:04:59, chiefs take 2:00:00", "HIS"),
        ("land 19:04:59, A12 3:06:08, B07 2:10:15, the attack takes 1:00:00", "HIS"),
        ("incoming 19:04:59 from a vill 2:10:15 away, i'm 3:06:08 away", "HIS"),
        # context C3: my own troops coming back
        ("land 19:04:59 tt 3:06:08, my def comes back in 1:00:00", "Whose troops"),
        ("land 19:04:59, tt 3:06:08, i'll be back in 0:10:00", "Whose troops"),
        # context C4: "HH:MM:SS send/launch <count or troop>"
        ("19:04:59 send 500 def tt 3:06:08", "when you send, or when it must land"),
        ("15:58:51 send 500 def tt 3:06:08", "when you send, or when it must land"),
        ("19:04:59 launch the nuke tt 3:06:08", "when you send, or when it must land"),
        # context C5: an H:MM:SS lead, gap or offset
        ("land 19:04:59 tt 3:06:08 and remind me 0:05:00 before", "reminder"),
        ("land 19:04:59 tt 3:06:08, 2nd wave 1:00:00 after that", "add or take off seconds"),
        ("land 19:04:59, A12 3:06:08, B07 2:10:15, 0:01:00 apart", "add or take off seconds"),
        ("land 19:04:59, A12 3:06:08, B07 2:10:15, each 0:01:00", "add or take off seconds"),
        # context C6: time to get ready, being online, a question about a time
        ("land 19:04:59 tt 3:06:08, i need 0:05:00 to get ready", "`0:05:00`"),
        ("land 19:04:59 tt 3:06:08 im at work for 4h", "`4h`"),
        ("land 19:04:59 tt 3:06:08, also how long is 2:10:15 in minutes?", "`2:10:15`"),
        ("nuke lands 19:04:59, my tt 3:06:08, i'll be away for 1:00:00", "more than one landing"),
        # context C7: a quoted answer
        ("> Troops needs to be sent at exactly: 15:58:51\nand with tt 2:10:15?", "one of my answers"),
        ("Troops needs to be sent at exactly: 15:58:51, but my tt is 2:10:15", "one of my answers"),
        # context N1: a troop row and a building row in one message
        ("nuke lands 19:04:59, my tt 3:06:08, wall bt 1:00:00", "build time"),
        ("nuke lands 19:04:59, my tt 3:06:08, residence needs 1:00:00", "build time"),
        ("nuke lands 19:04:59, my tt 3:06:08, the wall takes 1:00:00 to build", "build time"),
    ],
)
def test_round5_extra_review_asks(msg, says):
    kind, text = run(msg)
    assert kind == "ask" and says in text, text


def test_round5_extra_review_a_ww_row_keeps_troop_wording():
    # blind M1: "ww" (a village) without a build word no longer switches a send list to build wording
    assert answer(understand("19:04:59\n2:14:33 cap\n3:06:08 ww")).startswith("**Send list**, everything lands at")


def test_round5_extra_review_bidi_coordinates_in_a_list():
    # context M2: coordinates copied from Travian (U+202D/U+202C marks, U+2212 minus) are labels, not offsets
    kind, rows = run("land 19:04:59, from (‭12‬|‭−34‬) 3:06:08, from (5|7) 2:10:15")
    assert kind == "list" and sorted(rows.values()) == ["15:58:51", "16:54:44"]


@pytest.mark.parametrize(
    "msg",
    [
        "land 19:04:59 tt 3:06:08" + " " * 1750 + "3:06:09",
        "land 19:04:59 tt 3:06:08" + "\n" * 1750 + "3:06:09",
        "land 19:04:59 tt 3:06:08 " + "__" * 885,
        "1h_" * 600,
        "land 19:04:59 " + "1h " * 595,
        "land 19:04:59 " + "1h; " * 446,
        "land 19:04:59\n" + "a 1h\n" * 357,
        "land 19:04:59\n" + "1h_\n" * 446,
        "land 19:04:59 " + "1h_a " * 357,
        "land 19:04:59 " + "a 1h " * 360,
        "land 19:04:59\nA 3:06:08\nB 2:10:15\n" + "9 mmmmmmmmm " * 150,
    ],
)
def test_round5_extra_review_long_inputs_stay_fast(msg):
    # diff C7: under 50 ms each on a dev machine at 1,800 characters; the bound here leaves room for slow CI runners
    # (a quadratic regex takes seconds)
    import time

    msg = msg[:1800]
    best = 1e9
    for _ in range(3):
        t = time.perf_counter()
        try:
            understand(msg)
        except NotUnderstood:
            pass
        best = min(best, time.perf_counter() - t)
    assert best < 0.25
