import base64
import json
from datetime import datetime
from zoneinfo import ZoneInfo

from billy import watcher

LONDON = ZoneInfo("Europe/London")


def ts(y, mo, d, h, mi, s, ms=0):
    return datetime(y, mo, d, h, mi, s, ms * 1000, tzinfo=LONDON).timestamp()


def msg(data: dict, text: str = "⚔️ 1 new attack on 01 Capital") -> str:
    raw = base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")
    return f"{text}\n-# w1 {raw}"


READ = ts(2026, 12, 6, 16, 50, 52)  # the page with the countdowns came in
SENT = READ + 2


def atk(**over):
    d = {"v": 1, "k": "atk", "w": "laptop", "a": "NotThePooh", "vil": "01 Capital", "d": 123,
         "r": READ * 1000, "s": SENT * 1000,
         "x": [{"t": "attack", "h": "Bad Guy attacks 01 Capital", "n": 8047, "at": "at 19:04:59", "m": 0}]}
    d.update(over)
    return d


def test_landing_from_the_countdown():
    r = watcher.parse(msg(atk()))
    text = watcher.alert(r, SENT + 0.3)
    # 16:50:52 + 2:14:07 = 19:04:59
    assert "lands **19:04:59**" in text
    assert "01 Capital" in text and "NotThePooh" in text
    assert "`billy land 19:04:59 tt <your travel time>`" in text
    assert "⚠️" not in text and "clock is" not in text


def test_sorted_by_landing_and_counts_attacks_and_raids():
    x = [{"t": "raid", "h": "B", "n": 100, "at": "", "m": 0},
         {"t": "attack", "h": "A", "n": 50, "at": "", "m": 2}]
    text = watcher.alert(watcher.parse(msg(atk(x=x))), SENT)
    assert "1 real attack + 1 big raid" in text
    assert text.index("· A") < text.index("· B")
    assert "marked" in text


def test_watcher_clock_off_is_corrected():
    # the laptop clock is 30 s slow: its read and sent times are 30 s early
    r = watcher.parse(msg(atk(r=(READ - 30) * 1000, s=(SENT - 30) * 1000)))
    text = watcher.alert(r, SENT + 0.3)
    assert "lands **19:04:59**" in text
    assert "30 s slow" in text


def test_small_clock_difference_is_left_alone():
    r = watcher.parse(msg(atk()))
    assert watcher.skew(r, SENT + 1.5) == 0.0
    assert watcher.skew(r, SENT + 5) > 4


def test_game_clock_that_disagrees_is_shown():
    x = [{"t": "attack", "h": "A", "n": 8047, "at": "at 19:05:03", "m": 0}]
    text = watcher.alert(watcher.parse(msg(atk(x=x))), SENT)
    assert "lands **19:04:59**" in text and "⚠️ the game shows at 19:05:03" in text
    assert "from the game's countdown, ±1 s" in text


def test_game_clock_close_to_the_countdown_is_the_exact_second():
    # the countdown is ±1 s; the game's own arrival clock is exact: within 2 s, the game's clock is the landing
    for at, shown in (("at 19:05:00", "19:05:00"), ("at 19:04:57", "19:04:57"), ("at 19:04:59 hrs.", "19:04:59")):
        x = [{"t": "attack", "h": "A", "n": 8047, "at": at, "m": 0}]
        text = watcher.alert(watcher.parse(msg(atk(x=x))), SENT)
        assert f"lands **{shown}**" in text and "⚠️" not in text
        assert "the game's own arrival times" in text and f"`billy land {shown} tt" in text


def test_game_clock_across_midnight():
    x = [{"t": "attack", "h": "A", "n": 7 * 3600 + 9 * 60 + 7, "at": "at 00:00:00", "m": 0}]  # countdown: 23:59:59
    text = watcher.alert(watcher.parse(msg(atk(x=x))), SENT)
    assert "lands **00:00:00 (the next day)**" in text


def test_data_hidden_in_a_link():
    raw = msg(atk()).split("-# w1 ")[1]
    content = (f"⚔️ **1 new real attack** on **[01 Capital](https://ts3.x3.europe.travian.com/building?id=16&tt=1"
               f"&newdid=5#w1={raw})** (Pooh) · first in 2:14:07 (game: at 19:04:59)")
    r = watcher.parse(content)
    assert r is not None and r.village == "01 Capital" and r.attacks[0].in_s == 8047


def test_landing_the_next_day():
    x = [{"t": "attack", "h": "A", "n": 10 * 3600, "at": "", "m": 0}]
    text = watcher.alert(watcher.parse(msg(atk(x=x))), SENT)
    assert "02:50:52 (the next day)" in text


def test_game_text_cannot_ping_or_format():
    x = [{"t": "attack", "h": "<@123> **x** `y` @everyone", "n": 5, "at": "", "m": 0}]
    text = watcher.alert(watcher.parse(msg(atk(x=x, vil="_v_"))), SENT)
    assert "<@" not in text and "`y`" not in text and "\\*\\*x\\*\\*" in text and "\\_v\\_" in text


def test_not_a_report():
    assert watcher.parse("hello") is None
    assert watcher.parse("-# w1 !!!!!!!!") is None
    assert watcher.parse(msg({"v": 2, "k": "atk"})) is None
    assert watcher.parse(msg(atk(x=[]))) is None
    assert watcher.parse(msg(atk(r="soon"))) is None
    bad = atk()
    bad["x"][0]["n"] = -5
    assert watcher.parse(msg(bad)) is None


def st(due, ok=True, sent=SENT):
    return watcher.parse(msg({"v": 1, "k": "st", "w": "laptop", "a": "NotThePooh", "s": sent * 1000,
                              "due": due * 1000, "ok": ok}, "👀 watching"))


def test_quiet_and_back():
    seen = {}
    assert watcher.heard(seen, st(SENT + 900), 42, SENT) is None
    # within the grace period: nothing
    assert watcher.overdue(seen, SENT + 900 + watcher.GRACE - 1, since=0) == []
    out = watcher.overdue(seen, SENT + 900 + watcher.GRACE + 1, since=0)
    assert len(out) == 1 and out[0][0] == 42 and "gone quiet" in out[0][1] and "NotThePooh" in out[0][1]
    assert watcher.overdue(seen, SENT + 99_999, since=0) == []  # said once
    note = watcher.heard(seen, st(SENT + 5000, sent=SENT + 4000), 42, SENT + 4000)
    assert note and "is back" in note
    assert not watcher.load(watcher.dump(seen))[next(iter(seen))].quiet


def _quiet_seen():
    seen = {}
    watcher.heard(seen, st(SENT + 900), 42, SENT)
    assert watcher.overdue(seen, SENT + 900 + watcher.GRACE + 1, since=0)
    return seen


def st_off(off_flag=True, why="switched off"):
    d = {"v": 1, "k": "st", "w": "laptop", "a": "NotThePooh", "s": (SENT + 4000) * 1000,
         "due": (SENT + 30 * 86400) * 1000, "ok": False, "why": why}
    if off_flag:
        d["off"] = True
    return watcher.parse(msg(d, "⏸️ switched off"))


def test_switched_off_after_going_quiet_is_not_back():
    # seen live 2026-12-07: turning the watcher OFF made Billy say it was "back and looking again"
    for report in (st_off(), st_off(off_flag=False)):  # 1.3.0 sends off; 1.2.0 only why="switched off"
        seen = _quiet_seen()
        note = watcher.heard(seen, report, 42, SENT + 4000)
        assert note and "switched off" in note and "back and looking" not in note
        assert watcher.overdue(seen, SENT + 86400, since=0) == []  # and no "gone quiet" after it


def test_running_but_blind_after_going_quiet():
    seen = _quiet_seen()
    report = watcher.parse(msg({"v": 1, "k": "st", "w": "laptop", "a": "NotThePooh", "s": (SENT + 4000) * 1000,
                                "due": (SENT + 5000) * 1000, "ok": False, "why": "logged out"}, "🙈"))
    note = watcher.heard(seen, report, 42, SENT + 4000)
    assert note and "can't see the game: logged out" in note and "back and looking" not in note


def test_billy_away_does_not_count_against_the_watcher():
    seen = {}
    watcher.heard(seen, st(SENT + 900), 42, SENT)
    started = SENT + 10 * 3600  # Billy was down for hours
    assert watcher.overdue(seen, started + 60, since=started) == []


def test_attack_report_counts_as_alive():
    seen = {}
    watcher.heard(seen, st(SENT + 60), 42, SENT)
    watcher.heard(seen, watcher.parse(msg(atk())), 42, SENT + 30)
    assert watcher.overdue(seen, SENT + 60 + watcher.GRACE + 1, since=0) == []


def test_unit_speed_from_the_watch_window():
    from billy import speed
    dist = speed.distance(50, -52, -147, -33)
    travel = round(speed.travel(dist, 3, ts=3))  # catapults, TS 3: 21:51:58
    sent = READ - 120  # sent 2 min before the page was read; the village was last clear 8 min before that
    n = round(sent + travel - READ)
    x = [{"t": "attack", "h": "A", "n": n, "at": "", "m": 0, "ax": -147, "ay": -33}]
    report = watcher.parse(msg(atk(x=x, vx=50, vy=-52, lo=(READ - 600) * 1000, h="ts3.x3.europe.travian.com")))
    seen = {}
    text = watcher.alert(report, SENT, seen)
    assert "↳ speed: **catapults** (TS 3)" in text
    assert list(seen) == ["ts3.x3.europe.travian.com|-147|-33"]
    # the next attack from that village, a wider window: the TS it showed before narrows it down
    report2 = watcher.parse(msg(atk(x=x, vx=50, vy=-52, lo=(READ - 3 * 3600) * 1000, h="ts3.x3.europe.travian.com")))
    text2 = watcher.alert(report2, SENT + 60, seen)
    assert "↳ speed: **catapults** (TS 3)" in text2 and "TS 3" in text2


def test_unit_speed_unknown_without_an_earlier_look():
    x = [{"t": "attack", "h": "A", "n": 5000, "at": "", "m": 0, "ax": -147, "ay": -33}]
    text = watcher.alert(watcher.parse(msg(atk(x=x, vx=50, vy=-52))), SENT, {})
    assert "↳ speed:" not in text and "unknown this time" in text


def test_load_garbage():
    assert watcher.load("not json") == {}
    assert watcher.load(None) == {}
