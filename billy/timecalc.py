"""Exact Travian timing maths, in whole seconds of SERVER time.

Every public function computes its result in two independent ways and checks the
result forwards. A disagreement raises CalcError instead of returning a wrong time.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

DAY = 86_400

_CLOCK_RE = re.compile(r"^(\d{1,2}):(\d{2}):(\d{2})$")
_DURATION_RE = re.compile(r"^(\d+):(\d{2}):(\d{2})$")
_SHORT_DURATION_RE = re.compile(r"^(\d+):(\d{2})$")


class CalcError(ValueError):
    """Bad input, or the internal cross-checks disagreed."""


@dataclass(frozen=True)
class ClockTime:
    """A server-time clock reading, plus a day offset relative to the input day."""

    seconds: int  # 0..86399
    day_offset: int = 0  # -1 = the day before, +1 = the day after

    def __str__(self) -> str:
        h, rem = divmod(self.seconds, 3600)
        m, s = divmod(rem, 60)
        return f"{h:02d}:{m:02d}:{s:02d}"

    def day_note(self) -> str:
        if self.day_offset == 0:
            return ""
        if self.day_offset == -1:
            return "the day before"
        if self.day_offset == 1:
            return "the next day"
        sign = "+" if self.day_offset > 0 else ""
        return f"{sign}{self.day_offset} days"


def parse_clock(text: str) -> int:
    """'20:19:59' -> seconds since midnight. Seconds are required, because they matter."""
    m = _CLOCK_RE.match(text.strip())
    if not m:
        raise CalcError(f"`{text}` is not a time. Use HH:MM:SS, e.g. 20:19:59")
    h, mi, s = map(int, m.groups())
    if h > 23 or mi > 59 or s > 59:
        raise CalcError(f"`{text}` is not a valid time of day")
    return h * 3600 + mi * 60 + s


def parse_duration(text: str) -> int:
    """'0:44:43' or '25:01:02' -> seconds. 'M:SS' (e.g. '9:05') is accepted as minutes:seconds."""
    t = text.strip()
    m = _DURATION_RE.match(t)
    if m:
        h, mi, s = map(int, m.groups())
    else:
        m = _SHORT_DURATION_RE.match(t)
        if not m:
            raise CalcError(f"`{text}` is not a duration. Use H:MM:SS, e.g. 0:44:43")
        h, (mi, s) = 0, map(int, m.groups())
    if mi > 59 or s > 59:
        raise CalcError(f"`{text}` is not a valid duration")
    return h * 3600 + mi * 60 + s


def format_duration(seconds: int) -> str:
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}"


_ANCHOR = datetime(2000, 1, 10)  # arbitrary date; only differences matter


def _shift(clock_seconds: int, delta_seconds: int) -> ClockTime:
    """clock + delta, computed two ways, which must agree."""
    # Method 1: datetime arithmetic
    dt = _ANCHOR + timedelta(seconds=clock_seconds) + timedelta(seconds=delta_seconds)
    m1 = ClockTime(dt.hour * 3600 + dt.minute * 60 + dt.second, (dt.date() - _ANCHOR.date()).days)
    # Method 2: pure integer seconds
    total = clock_seconds + delta_seconds
    m2 = ClockTime(total % DAY, total // DAY)
    if m1 != m2:
        raise CalcError(f"internal check failed: {m1} vs {m2}")
    return m1


def _absolute(t: ClockTime) -> int:
    return t.day_offset * DAY + t.seconds


def send_time(landing: str, travel: str) -> ClockTime:
    """Send = Landing - Travel (also used for build start = finish - build time)."""
    land_s = parse_clock(landing)
    travel_s = parse_duration(travel)
    result = _shift(land_s, -travel_s)
    # Method 3: forward check, send + travel must equal the landing
    if _absolute(result) + travel_s != land_s:
        raise CalcError("internal forward check failed")
    return result


def landing_time(sent: str, travel: str) -> ClockTime:
    """Landing = Send + Travel (also used for finish = build start + build time)."""
    send_s = parse_clock(sent)
    travel_s = parse_duration(travel)
    result = _shift(send_s, travel_s)
    # Method 3: backward check, landing - travel must equal the send time
    if _absolute(result) - travel_s != send_s:
        raise CalcError("internal backward check failed")
    return result


def follow_home_send(his_landing: str, his_return: str, my_travel: str) -> tuple[ClockTime, ClockTime]:
    """Hit his troops the second they get home. Returns (his home time, my send time)."""
    land_s = parse_clock(his_landing)
    ret_s = parse_duration(his_return)
    my_s = parse_duration(my_travel)
    home = _shift(land_s, ret_s)
    send = _shift(land_s, ret_s - my_s)
    if _absolute(send) + my_s != _absolute(home):
        raise CalcError("internal forward check failed")
    return home, send
