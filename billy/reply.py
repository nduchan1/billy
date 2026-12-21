"""Build Billy's answers from an understood request. All maths goes through timecalc (and clock).

Without `now`, answers are pure clock arithmetic (the triple-checked timecalc results). With `now`
(the current unix time), the landing/send clock is placed on its real day, everything is computed in
real time through UTC (so the London clock-change nights come out right), the answer says how long
until the send, and the sends come back as plan rows that ⏰ reminders can be made from.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from billy import clock
from billy.store import PlanRow
from billy.timecalc import ClockTime, follow_home_send, format_duration, landing_time, parse_clock, parse_duration, send_time
from billy.understand import NotUnderstood, Request

DAY = 86_400
REMINDER_HINT = "-# React ⏰ and I'll remind you 2 min before each send (or reply `billy remind me 5 min before`)."
DST_NOTE = (
    "🕐 The clocks change in between (London summer/winter time). I counted real time, so this is "
    "1 hour different from plain clock maths."
)


@dataclass
class Answer:
    text: str
    rows: list[PlanRow] = field(default_factory=list)  # sends that ⏰ reminders can be made from


def _when(t: ClockTime) -> str:
    note = t.day_note()
    return f"{t} ({note})" if note else str(t)


def _abs(t: ClockTime) -> int:
    return t.day_offset * DAY + t.seconds


class _Timeline:
    """Places the given clock on its real day and turns clock results into real moments."""

    def __init__(self, anchor_clock: str, now: float | None, forward: bool, *, past_tense: bool = False, shift: int = 0,
                 day: str = "", placed: float | None = None):
        """placed: the moment the player asked (or edited the question), when Billy answers later than that (he was
        restarting, or his update of the answer failed): the clock is placed as it was then. Countdowns and the
        sends still to come are about now (the caller's `now`)."""
        self.dst = False
        if now is None:
            self.anchor_ts = None
            return
        at = now if placed is None else placed
        secs = parse_clock(anchor_clock)
        if forward and past_tense:  # "sent at 02:00:00": the last one (or one in the next hour)
            self.anchor_ts = clock.occurrence(secs, at, past=23 * 3600, future=3600)
        elif forward:  # a send time: the nearest one (already sent, or about to be)
            self.anchor_ts = clock.occurrence(secs, at, past=12 * 3600, future=12 * 3600)
        else:
            # A landing/finish: the coming one (or one that passed less than an hour ago). With `shift`
            # (follow-home: my send = his hit + shift), it's MY SEND that is placed like that, so a hit
            # that already happened still gives today's send.
            self.anchor_ts = clock.occurrence(secs, at - shift, past=3600, future=23 * 3600)
        want = {"tomorrow": 1, "yesterday": -1}.get(day)
        if want is not None and clock.server_date(self.anchor_ts) != clock.server_date(at) + timedelta(days=want):
            # "land 19:04:59 tomorrow" asked in the morning: the next 19:04:59 is today's. Billy plans within the
            # next 23 hours, so he asks instead of planning (and reminding) a day early.
            on = {0: "today", -1: "yesterday", 1: "tomorrow"}.get(
                (clock.server_date(self.anchor_ts) - clock.server_date(at)).days, "on another day")
            raise NotUnderstood(
                f"You said {day}, but I'd place `{anchor_clock}` {on} (I plan within the next 23 hours, or the last 23 "
                f"hours for a send that already happened). Give me just the times when it's that close."
            )

    def moment(self, pure: ClockTime, delta: int) -> tuple[str, float | None]:
        """Display text for a result `delta` seconds from the anchor, and its real time."""
        if self.anchor_ts is None:
            return _when(pure), None
        ts = self.anchor_ts + delta
        m = clock.moment(ts, self.anchor_ts)
        if (m.clock, m.day_offset) != (str(pure), pure.day_offset):
            self.dst = True  # plain clock maths would be an hour off: show real time
        return m.label(), ts


def _countdown(ts: float | None, now: float | None, past_word: str) -> str:
    if ts is None or now is None:
        return ""
    if ts >= now:
        return f"⏳ {clock.relative(ts, now)}"
    return f"⚠️ {past_word} {clock.relative(ts, now)}"


def _user(label: str) -> int | None:
    if label.startswith("<@"):
        digits = "".join(ch for ch in label.split(">")[0] if ch.isdigit())
        return int(digits) if digits else None
    return None


def _forward(req: Request, now: float | None, placed: float | None = None) -> Answer:
    """A send / build start time was given: work out when it lands / finishes."""
    building = req.kind == "build"
    head = "🛬 Building finishes at exactly:" if building else "🛬 Troops land at exactly:"
    given = "Started" if building else "Sent"
    dur_word = "Build time" if building else "Travel"
    tl = _Timeline(req.sent, now, forward=True, past_tense=req.sent_past, day=req.day, placed=placed)

    if len(req.durations) == 1:
        _, dur = req.durations[0]
        d = parse_duration(dur)
        shown, ts = tl.moment(landing_time(req.sent, dur), d)
        lines = [head, f"# **{shown}**", f"• {given}: {req.sent} • {dur_word}: {format_duration(d)}"]
        cd = _countdown(ts, now, "finished" if building else "landed")
        if cd:
            lines.append(cd)
        if tl.dst:
            lines.append(DST_NOTE)
        return Answer("\n".join(lines))

    rows = []
    for i, (label, dur) in enumerate(req.durations, 1):
        d = parse_duration(dur)
        pure = landing_time(req.sent, dur)
        shown, ts = tl.moment(pure, d)
        rows.append((_abs(pure), i, shown, label or f"#{i}", format_duration(d), ts))
    rows.sort(key=lambda r: (r[0], r[1]))
    what = "started" if building else "sent"
    verb = "finishes" if building else "lands"
    lines = [f"🛬 **Landing list**, everything {what} at **{req.sent}**:"]
    lines += [f"• {verb} **{shown}** {name} ({dur_word.lower()} {dur})" for _, _, shown, name, dur, _ in rows]
    if tl.dst:
        lines.append(DST_NOTE)
    return Answer("\n".join(lines))


def compose(req: Request, now: float | None = None, *, hint: bool = True, placed: float | None = None) -> Answer:
    """`hint`: end answers that have sends with the "react ⏰" line (not in DMs, where ⏰ can't work). `placed`: when
    the player asked, for an answer worked out later (see _Timeline): the clock is placed as it was then, while the
    countdowns and the ⏰ plan (only sends still to come) are about `now`."""
    if req.forward:
        return _forward(req, now, placed)

    if req.kind == "follow":
        my = req.durations[0][1]
        home, send = follow_home_send(req.target, req.his_return, my)
        ret_s, my_s = parse_duration(req.his_return), parse_duration(my)
        tl = _Timeline(req.target, now, forward=False, shift=ret_s - my_s, day=req.day, placed=placed)
        home_shown, _ = tl.moment(home, ret_s)
        send_shown, send_ts = tl.moment(send, ret_s - my_s)
        lines = [
            "Troops needs to be sent at exactly:",
            f"# **{send_shown}**",
            f"• He hits: {req.target} • His troops home: {home_shown}",
            f"• His return: {format_duration(ret_s)} • Your travel: {format_duration(my_s)}",
        ]
        rows: list[PlanRow] = []
        cd = _countdown(send_ts, now, "that was")
        if cd:
            lines.append(cd)
        if tl.dst:
            lines.append(DST_NOTE)
        if send_ts is not None and now is not None and send_ts > now:
            rows.append(PlanRow(send_ts, send_shown, "", None, f"his troops home {home_shown} • your travel {format_duration(my_s)}"))
            if hint:
                lines.append(REMINDER_HINT.replace("each send", "it"))
        return Answer("\n".join(lines), rows)

    building = req.kind == "build"
    head = "Start building at exactly:" if building else "Troops needs to be sent at exactly:"
    what = "Finishes" if building else "Lands"
    dur_word = "Build time" if building else "Travel"
    verb = "start building" if building else "send"
    tl = _Timeline(req.target, now, forward=False, day=req.day, placed=placed)

    if len(req.durations) == 1:
        _, dur = req.durations[0]
        d = parse_duration(dur)
        shown, ts = tl.moment(send_time(req.target, dur), -d)
        lines = [head, f"# **{shown}**", f"• {what}: {req.target} • {dur_word}: {format_duration(d)}"]
        cd = _countdown(ts, now, "that was")
        if cd:
            lines.append(cd)
        if tl.dst:
            lines.append(DST_NOTE)
        plan: list[PlanRow] = []
        if ts is not None and now is not None and ts > now:
            plan.append(PlanRow(ts, shown, "", None, f"{what.lower()} {req.target} • {dur_word.lower()} {format_duration(d)}", verb))
            if hint:
                lines.append(REMINDER_HINT.replace("each send", "it" if not building else "the start"))
        return Answer("\n".join(lines), plan)

    rows = []
    for i, (label, dur) in enumerate(req.durations, 1):
        d = parse_duration(dur)
        pure = send_time(req.target, dur)
        shown, ts = tl.moment(pure, -d)
        rows.append((_abs(pure), i, shown, label or f"#{i}", format_duration(d), ts))
    # Same second: movements resolve in SEND order, so keep the player's order (nuke before chiefs).
    rows.sort(key=lambda r: (r[0], r[1]))
    lines = [f"**Send list**, everything {what.lower()} at **{req.target}**:"]
    lines += [f"• **{shown}** {name} ({dur_word.lower()} {dur})" for _, _, shown, name, dur, _ in rows]
    seconds = [r[0] for r in rows]
    if len(set(seconds)) < len(seconds):
        lines.append("⚠️ Some rows share the same second: send those **top to bottom** (same second = send order).")
    if now is not None:
        future = [r for r in rows if r[5] is not None and r[5] > now]
        passed = len(rows) - len(future)
        if future:
            lines.append(f"⏳ first send {clock.relative(future[0][5], now)}")
        if passed:
            lines.append(f"⚠️ {passed} of these {'have' if passed > 1 else 'has'} already passed.")
    if tl.dst:
        lines.append(DST_NOTE)
    plan = []
    if now is not None:
        for _, _, shown, name, dur, ts in rows:
            if ts is not None and ts > now:
                plan.append(PlanRow(ts, shown, name, _user(name), f"{what.lower()} {req.target} • {dur_word.lower()} {dur}", verb))
        if plan and hint:
            lines.append(REMINDER_HINT if not building else REMINDER_HINT.replace("each send", "each start"))
    return Answer("\n".join(lines), plan)


def answer(req: Request, now: float | None = None) -> str:
    return compose(req, now).text


def chunks(text: str, limit: int = 1990) -> list[str]:
    """Split a reply into Discord-sized messages (max 2000 characters), on line breaks."""
    parts: list[str] = []
    current = ""
    for line in text.split("\n"):
        while len(line) > limit:
            if current:
                parts.append(current)
                current = ""
            parts.append(line[:limit])
            line = line[limit:]
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > limit:
            parts.append(current)
            current = line
        else:
            current = candidate
    parts.append(current)
    return parts
