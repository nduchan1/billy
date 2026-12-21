"""Understand reminder requests and server-clock settings."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, time as dtime, timedelta

from billy import clock
from billy.clock import DAY

MENTION_RE = re.compile(r"<@!?(\d+)>")
_UNIT = {
    "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
    "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
    "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
    "d": 86400, "day": 86400, "days": 86400,
}
_WORD_AMOUNT = {
    "a couple of": 2, "a few": 3, "half an": 0.5, "half a": 0.5, "an": 1, "a": 1, "one": 1, "two": 2, "three": 3,
    "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}
_WORDAMT = "|".join(re.escape(k).replace(r"\ ", r"\s+") for k in sorted(_WORD_AMOUNT, key=len, reverse=True))
# One amount with its unit: "5m", "30 sec", "an hour", "half an hour". Word amounts need a full unit word.
_PART = (
    r"(?:(\d+(?:[.,]\d+)?)\s*(days?|d|hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)(?:\b|(?=\d))"
    rf"|({_WORDAMT})\s+(days?|hours?|hrs?|minutes?|mins?|seconds?|secs?)\b)"
)
# "1h 30m", "5m30s", "an hour and 10 min". The separator must match whitespace in exactly one way: an
# ambiguous "\s*(?:,|and)?\s*" made a reminder with ~20 durations take minutes (catastrophic backtracking).
_PARTS = rf"{_PART}(?:(?:\s*(?:,|and)\s*|\s*){_PART})*"
_PART_RE = re.compile(_PART, re.IGNORECASE)
_DUR_RE = re.compile(rf"\bin\s+({_PARTS})", re.IGNORECASE)
_WORD_DUR = {
    "an hour and a half": 5400, "one and a half hours": 5400, "a minute and a half": 90, "half a minute": 30,
    "a half hour": 1800, "quarter of an hour": 900, "a quarter of an hour": 900, "a quarter": 900,
}
_WORD_DUR_RE = re.compile(r"\bin\s+(" + "|".join(sorted(map(re.escape, _WORD_DUR), key=len, reverse=True)) + r")\b", re.I)
_CLOCK = r"(?<!\d)(?<!\d:)(\d{1,2}):(\d{2})(?::(\d{2}))?(?!\d)(?!:\d)"
_AT_RE = re.compile(rf"(?:\bat\s+)?{_CLOCK}", re.IGNORECASE)
# "5 min before 15:58:51", "1 min before my send at 15:58:51", "15:58:51 minus 2 min"
_NCLOCK = r"(?<!\d)(?<!\d:)(?P<h>\d{1,2}):(?P<mi>\d{2})(?::(?P<s>\d{2}))?(?!\d)(?!:\d)"
_OFFSET_BEFORE_RE = re.compile(
    rf"(?P<amount>{_PARTS})\s+(?P<rel>before|after|prior\s+to|ahead\s+of|b4|earlier\s+than|later\s+than)\s+"
    rf"(?P<gap>(?:[\w']+\s+){{0,8}}?)(?:at\s+)?\(?\s*{_NCLOCK}\s*\)?",
    re.IGNORECASE,
)
_OFFSET_AFTER_RE = re.compile(
    rf"(?:\bat\s+)?{_NCLOCK}\s*\)?\s*(?P<rel>minus|plus|-|\+)\s*(?P<amount>{_PARTS})", re.IGNORECASE
)
_DAY_RE = re.compile(r"\b(tomorrow|tmrw|tmr|today|tonight)\b", re.IGNORECASE)
# A clock right after a landing or attack word is part of the reminder text, never the reminder time.
_LANDING_BEFORE_RE = re.compile(
    r"\b(?:land\w*|arriv\w*|hits?|hitting|impact\w*|incoming|finish\w*|walk\w*|eta|arr|ldg|lnd)\s*:?\s+(?:at\s+|in\s+)?$"
    r"|\bfor\s+(?:the\s+)?$|\b(?:attack|nuke|chiefs?|wave|incoming)\s+(?:lands?\s+(?:at\s+|in\s+)?)?$",
    re.IGNORECASE,
)
_LANDING_AFTER_RE = re.compile(r"^\s*(?:attack|hit|hits|landing|nuke|wave|chiefs?|incoming)\b", re.IGNORECASE)
# ... and so is a travel time ("tt 3:06:08" is not the clock time 03:06:08).
_TRAVEL_BEFORE_RE = re.compile(r"\b(?:tt|travel\w*|takes?|duration|return\w*)\s*:?\s*$", re.IGNORECASE)
_REMIND_RE = re.compile(
    r"^(?:(?:pls|please|plz|kindly|can\s+(?:you|u)|could\s+(?:you|u)|would\s+(?:you|u)|hey|yo)[\s,]+)*"
    r"(?P<verb>remind(?:me)?|ping|alert|notify|wake|set\s+(?:a\s+)?reminder|reminder(?!\s*:))\b\s*(?P<rest>.*)$",
    re.IGNORECASE | re.DOTALL,
)
_WHO_ITEM = r"(?:me|myself|<@!?\d+>)"
_WHO_RE = re.compile(rf"^({_WHO_ITEM}(?:[\s,]*(?:(?:and|&)\s*)?{_WHO_ITEM})*)\s*", re.IGNORECASE)
_GROUP_WHO_RE = re.compile(
    r"^(?:us|all|every(?:one|body|1)?|team|the\s+team|guys|people|y'?all|them|@everyone|@here)\b", re.IGNORECASE
)
MAX_TEXT = 1500
_LEAD_RE = re.compile(r"^\s*(?:to|that|about|of|:|-|,)(?:\s+|$)", re.IGNORECASE)

MAX_SECONDS = 7 * DAY


class ReminderError(ValueError):
    pass


@dataclass
class ReminderRequest:
    due_ts: float
    text: str
    targets: list[int]  # mentioned users; the author is added when include_author (or nobody was mentioned)
    server_clock: str = ""  # set when a clock time was used
    anchor_ts: float | None = None  # "5 min before 15:58:51": the 15:58:51 moment it leads up to
    include_author: bool = True
    note: str = ""  # e.g. "that has already passed, so I'll ping you right away"
    notes: list[str] = field(default_factory=list)


def is_reminder(text: str) -> bool:
    return bool(_REMIND_RE.match(text.strip()))


def _clean(what: str) -> str:
    what = _LEAD_RE.sub("", what.strip())
    what = re.sub(r"\(\s*\)|^\s*\)|\(\s*$", "", what)
    what = re.sub(r"\s+([,.;!?])", r"\1", re.sub(r"\s{2,}", " ", what))
    what = re.sub(r"^(?:at|my)\s*$", "", what.strip())
    return what.strip(" .,") or "(no text)"


def _seconds(phrase: str) -> float:
    total = 0.0
    for m in _PART_RE.finditer(phrase):
        if m.group(1):
            total += float(m.group(1).replace(",", ".")) * _UNIT[m.group(2).lower()]
        else:
            amount = _WORD_AMOUNT[re.sub(r"\s+", " ", m.group(3).lower())]
            total += amount * _UNIT[m.group(4).lower()]
    return total


def _span(seconds: float) -> str:
    seconds = abs(round(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    parts = [f"{h} h" if h else "", f"{m} min" if m else "", f"{s} s" if s else ""]
    return " ".join(p for p in parts if p) or "0 s"


def _due_at(
    now_ts: float, h: int, mi: int, s: int, offset: float, day_word: str | None
) -> tuple[float, float, str]:
    """When to remind for clock h:mi:s plus `offset` seconds. Returns (due, anchor, note).

    The DAY comes from the clock itself, never from the reminder time: "2 min before 03:00:30" asked at
    02:59:00 is for the 03:00:30 a minute and a half away, so Billy pings right away instead of silently
    moving it to tomorrow; "10 min after 23:55:00" asked at 00:02 is for last night's 23:55. A clock
    (or "N after" a clock) that passed less than an hour ago is asked about rather than moved to tomorrow.
    """
    if h > 23 or mi > 59 or s > 59:
        raise ReminderError(f"`{h}:{mi:02d}:{s:02d}` isn't a valid time.")
    hhmmss = f"{h:02d}:{mi:02d}:{s:02d}"
    secs = h * 3600 + mi * 60 + s
    today = clock.server_date(now_ts)
    days = {d: today + timedelta(days=d) for d in (-1, 0, 1, 2)}
    # rough times (fine for choosing a day, even for readings a clock-change night skips or repeats)
    est = {d: datetime.combine(day, dtime(h, mi, s), tzinfo=clock.SERVER_TZ).timestamp() for d, day in days.items()}

    def exact(d: int) -> float:
        found = clock.readings(days[d], secs)
        if len(found) == 1:
            return found[0]
        err = clock.skipped_error if not found else clock.doubled_error
        raise ReminderError(f"{err(days[d], secs)} Use a time from now instead, like `in 2h 30m`.")

    if day_word in ("tomorrow", "tmrw", "tmr"):
        d = 1
    elif day_word == "today":
        d = 0
    else:
        # offset > 0 ("10 min after X"): the reminder moment decides; otherwise the clock itself does
        point = (lambda d: est[d] + offset) if offset > 0 else (lambda d: est[d])
        passed = [d for d in days if point(d) <= now_ts]
        ahead = [d for d in days if point(d) > now_ts]
        last = max(passed) if passed else None
        d = min(ahead)
        if last is not None and now_ts - point(last) <= 3600:
            what = f"{_span(offset)} after `{hhmmss}`" if offset > 0 else f"`{hhmmss}`"
            word = "today" if days[d] == today else "tomorrow"  # just after midnight, the next one is today's
            raise ReminderError(
                f"{what} was {_span(now_ts - point(last))} ago. Did you mean the one {word}? "
                f"Then add `{word}`, e.g. `billy remind me {word} {hhmmss} ...`."
            )
    anchor = exact(d)
    due = anchor + offset
    note = ""
    if due <= now_ts:
        if anchor > now_ts:
            note = (
                f"{_span(offset)} before `{hhmmss}` has already passed ({hhmmss} is in {_span(anchor - now_ts)}), "
                f"so I'll ping right away."
            )
            due = now_ts + 1
        else:
            raise ReminderError(f"`{hhmmss}` has already passed today.")
    if due - now_ts > MAX_SECONDS:
        raise ReminderError("I can only remind up to 7 days ahead.")
    return due, anchor, note


def parse_reminder(text: str, now_ts: float) -> ReminderRequest:
    m = _REMIND_RE.match(text.strip())
    if not m:
        raise ReminderError("That's not a reminder.")
    verb, rest = m.group("verb").lower(), m.group("rest")
    if verb == "remindme" or "reminder" in verb:
        rest = "me " + rest  # "remindme in 10 min", "set reminder in 10 min"
    if _GROUP_WHO_RE.match(rest.strip()):
        raise ReminderError(
            "Who exactly? I only ping people I'm told about, so mention them: "
            "`billy remind me @Kvis @Pelle in 10 min to send chiefs`."
        )
    who = _WHO_RE.match(rest)
    if not who:
        raise ReminderError("Who should I remind? Try `billy remind me in 20 minutes to send an attack`.")
    targets = [int(x) for x in MENTION_RE.findall(who.group(1))]
    include_author = not targets or bool(re.search(r"\b(?:me|myself)\b", who.group(1), re.IGNORECASE))
    rest = rest[who.end():]
    if len(rest) > MAX_TEXT:
        raise ReminderError(f"That reminder is too long for me (max {MAX_TEXT} characters). Can you shorten it?")

    weekday = re.search(
        r"\b(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?\b|\bday\s+after\s+tomorrow\b", rest, re.IGNORECASE
    )
    if weekday:
        raise ReminderError(
            "I can't do weekdays yet. Say `tomorrow at 08:00`, or a time from now like `in 2 days` or `in 5h 30m`."
        )
    day = _DAY_RE.search(rest)
    day_word = day.group(1).lower() if day else None
    if day:
        rest = rest[: day.start()] + " " + rest[day.end():]

    # "5 min before 15:58:51" / "15:58:51 minus 2 min": an offset from a clock time
    off = _OFFSET_BEFORE_RE.search(rest)
    if off:
        rel = re.sub(r"\s+", " ", off.group("rel").lower())
        sign = -1 if rel in ("before", "prior to", "ahead of", "b4", "earlier than") else 1
        h, mi, s = int(off.group("h")), int(off.group("mi")), int(off.group("s") or 0)
        due, anchor, note = _due_at(now_ts, h, mi, s, sign * _seconds(off.group("amount")), day_word)
        what = rest[: off.start()] + " " + off.group("gap") + " " + rest[off.end():]
        return ReminderRequest(
            due, _clean(what), targets, f"{h:02d}:{mi:02d}:{s:02d}", anchor, include_author, note
        )
    off = _OFFSET_AFTER_RE.search(rest)
    if off:
        sign = -1 if off.group("rel").lower() in ("minus", "-") else 1
        h, mi, s = int(off.group("h")), int(off.group("mi")), int(off.group("s") or 0)
        due, anchor, note = _due_at(now_ts, h, mi, s, sign * _seconds(off.group("amount")), day_word)
        what = _clean(rest[: off.start()] + " " + rest[off.end():])
        return ReminderRequest(due, what, targets, f"{h:02d}:{mi:02d}:{s:02d}", anchor, include_author, note)

    w = _WORD_DUR_RE.search(rest)
    d = None if w else _DUR_RE.search(rest)
    if d:
        tail = rest[d.end():]
        if re.match(r"\s*\d+(?![\d:.,])(?!\s*(?:h|hrs?|hours?|m|mins?|minutes?|s|secs?|seconds?)\b)", tail, re.IGNORECASE):
            n = tail.split()[0]
            raise ReminderError(f"`{d.group(1).strip()} {n}`: {n} what? Write it with units, e.g. `in 1h 30m`.")

    clocks = []
    for c in _AT_RE.finditer(rest):
        before, after = rest[: c.start(1)], rest[c.end():]
        if _LANDING_BEFORE_RE.search(before) or _TRAVEL_BEFORE_RE.search(before):
            continue  # "that lands in 3:06:08", "landing 19:04:59", "tt 3:06:08": part of the text
        clocks.append((c, bool(_LANDING_AFTER_RE.match(after)), bool(re.search(r"\bin\s*$", before))))
    plain = [c for c, attack_after, in_ in clocks if not attack_after and not in_]
    if not plain and not (d or w):
        plain = [c for c, attack_after, in_ in clocks if not in_]  # "remind me at 15:58:51 attack his cap"
    in_clocks = [c for c, _, in_ in clocks if in_]

    if not plain and not (d or w) and in_clocks:
        # "remind me in 1:30:00": relative, not the clock time 01:30
        ic = in_clocks[0]
        h, mi, s = int(ic.group(1)), int(ic.group(2)), ic.group(3)
        if s is None:
            raise ReminderError(
                f"Do you mean in {h} h {mi} min or in {h} min {mi} s? Write `in {h}h {mi}m` or `in {h}m {mi}s`."
            )
        seconds = h * 3600 + mi * 60 + int(s)
        if not 0 < seconds <= MAX_SECONDS:
            raise ReminderError("I can only remind from 1 second up to 7 days ahead.")
        start = rest.rfind("in", 0, ic.start(1))
        return ReminderRequest(
            now_ts + seconds, _clean(rest[:start] + " " + rest[ic.end():]), targets, include_author=include_author
        )

    landing = [c for c in _AT_RE.finditer(rest) if _LANDING_BEFORE_RE.search(rest[: c.start(1)])]
    if landing and not (d or w or plain):
        x = landing[0].group(0).strip()
        raise ReminderError(
            f"`{x}` looks like a landing time. Tell me when to remind you, e.g. "
            f"`billy remind me 15:58:51 to send def` (ask me for the send time first)."
        )
    if len(plain) > 1:
        raise ReminderError("I found more than one time for that reminder. Give me just one.")
    a = plain[0] if plain else None
    found = [x for x in (d, w, a) if x]
    if len(found) != 1:
        if not found:
            raise ReminderError("When? Say `in 20 minutes`, `in 1h 30m` or `13:30` (server time).")
        raise ReminderError("I found more than one time for that reminder. Give me just one.")
    hit = found[0]
    what = _clean(rest[: hit.start()] + " " + rest[hit.end():])

    if hit is d or hit is w:
        seconds = _WORD_DUR[w.group(1).lower()] if hit is w else _seconds(d.group(1))
        if seconds <= 0:
            raise ReminderError("That's no time at all. 🙂")
        if seconds > MAX_SECONDS:
            raise ReminderError("I can only remind up to 7 days ahead.")
        return ReminderRequest(now_ts + seconds, what, targets, include_author=include_author)

    h, mi, s = int(a.group(1)), int(a.group(2)), int(a.group(3) or 0)
    due, _, note = _due_at(now_ts, h, mi, s, 0, day_word)
    return ReminderRequest(due, what, targets, f"{h:02d}:{mi:02d}:{s:02d}", None, include_author, note)


# --- server clock -------------------------------------------------------------

_ASK_CLOCK_RE = re.compile(r"^(what'?s?\s+(the\s+)?(server\s+)?time(\s+is\s+it)?|(server\s*)?time|clock)\??$", re.IGNORECASE)
_SET_CLOCK_RE = re.compile(r"^(?:set\s+)?server\s*time\s*(?:is|=|:)", re.IGNORECASE)


def is_clock_question(text: str) -> bool:
    return bool(_ASK_CLOCK_RE.match(text.strip()))


def is_set_clock(text: str) -> bool:
    return bool(_SET_CLOCK_RE.match(text.strip()))



_CANCEL_RE = re.compile(r"^(?:cancel|delete|remove|forget|stop)\s+(?:reminder\s*)?#?(\d+)$", re.IGNORECASE)
_LIST_RE = re.compile(r"^((my|all|list|show)\s+)?reminders?(\s+list)?\??$", re.IGNORECASE)


def parse_cancel(text: str) -> int | None:
    m = _CANCEL_RE.match(text.strip())
    return int(m.group(1)) if m else None


def is_list(text: str) -> bool:
    return bool(_LIST_RE.match(text.strip()))


# Re-exported for callers that import them from here.
SERVER_TZ = clock.SERVER_TZ
server_clock = clock.server_clock
