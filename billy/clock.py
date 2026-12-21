"""Travian server time (= London time, https://time.is/London) and real moments in time.

A clock reading like 19:04:59 only becomes a real moment once we know which day it is on.
On the two nights a year when London changes its clocks, plain clock arithmetic is an hour
off; everything here works through UTC with zoneinfo, so those nights come out right.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo

SERVER_TZ = ZoneInfo("Europe/London")
DAY = 86_400


class ClockError(ValueError):
    """A clock reading that doesn't exist, or exists twice, on that day (clock-change nights)."""


def server_clock(ts: float) -> str:
    """Server (London) clock reading for a unix time, as HH:MM:SS."""
    return datetime.fromtimestamp(ts, SERVER_TZ).strftime("%H:%M:%S")


def server_date(ts: float) -> date:
    return datetime.fromtimestamp(ts, SERVER_TZ).date()


def readings(day: date, seconds: int) -> list[float]:
    """Every unix time when the London clock shows `seconds` (since midnight) on `day`:
    none for a reading the spring change skips, two for one the autumn change repeats."""
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    naive = datetime.combine(day, dtime(h, m, s))
    first = naive.replace(tzinfo=SERVER_TZ, fold=0)
    second = naive.replace(tzinfo=SERVER_TZ, fold=1)
    round_trip = first.astimezone(ZoneInfo("UTC")).astimezone(SERVER_TZ).replace(tzinfo=None)
    if round_trip != naive:
        return []
    if first.utcoffset() != second.utcoffset():
        return sorted({first.timestamp(), second.timestamp()})
    return [first.timestamp()]


def _hhmmss(seconds: int) -> str:
    h, rem = divmod(seconds, 3600)
    return f"{h:02d}:{rem // 60:02d}:{rem % 60:02d}"


def skipped_error(day: date, seconds: int) -> ClockError:
    return ClockError(f"`{_hhmmss(seconds)}` doesn't exist on {day:%a %d %b}: the clocks jump forward an hour that night.")


def doubled_error(day: date, seconds: int) -> ClockError:
    return ClockError(
        f"`{_hhmmss(seconds)}` happens twice on {day:%a %d %b} (the clocks go back an hour at 02:00), so I "
        f"can't tell which one you mean."
    )


def at(day: date, seconds: int) -> float:
    """The unix time when the London clock shows `seconds` (since midnight) on `day`.

    Raises ClockError for a reading that is skipped (spring) or happens twice (autumn).
    """
    found = readings(day, seconds)
    if not found:
        raise skipped_error(day, seconds)
    if len(found) > 1:
        raise doubled_error(day, seconds)
    return found[0]


def occurrence(seconds: int, now_ts: float, past: float, future: float) -> float:
    """The moment the clock reads `seconds` within (now - past, now + future].

    `past` + `future` should be at most a day; the nearest fitting moment wins. A day on which the
    reading is skipped just has no candidate; a reading that happens twice is only a problem (ClockError)
    when both of its moments fit the window.
    """
    today = server_date(now_ts)
    h, rem = divmod(seconds, 3600)
    t = dtime(h, *divmod(rem, 60))
    best = None
    skipped = None  # a day in the window on which the reading doesn't exist
    for d in (-1, 0, 1, 2):
        day = today + timedelta(days=d)
        found = readings(day, seconds)
        if not found:
            estimate = datetime.combine(day, t, tzinfo=SERVER_TZ).timestamp()
            if now_ts - past < estimate <= now_ts + future:
                skipped = (day, estimate)
            continue
        fits = [ts for ts in found if now_ts - past < ts <= now_ts + future]
        if len(fits) > 1:
            raise doubled_error(day, seconds)
        for ts in fits:
            if best is None or abs(ts - now_ts) < abs(best - now_ts):
                best = ts
    if skipped and (best is None or abs(skipped[1] - now_ts) < abs(best - now_ts)):
        raise skipped_error(skipped[0], seconds)  # they mean the night the clocks jump: ask
    if best is None:  # only right next to a clock change (a 23/25-hour day): take the next one
        for d in (0, 1, 2):
            later = [ts for ts in readings(today + timedelta(days=d), seconds) if ts > now_ts]
            if later:
                return later[0]
        raise skipped_error(today + timedelta(days=1), seconds)
    return best


def relative(ts: float, now_ts: float) -> str:
    """'in 12 min 34 s' / '2 min 5 s ago' / 'now'."""
    delta = round(ts - now_ts)
    if delta == 0:
        return "now"
    span = abs(delta)
    h, rem = divmod(span, 3600)
    m, s = divmod(rem, 60)
    if h:
        text = f"{h} h {m} min"
    elif m:
        text = f"{m} min {s} s"
    else:
        text = f"{s} s"
    return f"in {text}" if delta > 0 else f"{text} ago"


@dataclass(frozen=True)
class Moment:
    """A real moment shown as a server clock reading plus its day relative to an anchor day."""

    ts: float
    clock: str
    day_offset: int
    repeat: int = 0  # 1 or 2 when this reading happens twice that night (clocks go back): which one

    def label(self) -> str:
        if self.day_offset == 0:
            text = self.clock
        elif self.day_offset == -1:
            text = f"{self.clock} (the day before)"
        elif self.day_offset == 1:
            text = f"{self.clock} (the next day)"
        else:
            sign = "+" if self.day_offset > 0 else ""
            text = f"{self.clock} ({sign}{self.day_offset} days)"
        if self.repeat:
            text += " (1st, before the clocks go back)" if self.repeat == 1 else " (2nd, after the clocks go back)"
        return text


def moment(ts: float, anchor_ts: float) -> Moment:
    local = datetime.fromtimestamp(ts, SERVER_TZ)
    naive = local.replace(tzinfo=None)
    first, second = naive.replace(tzinfo=SERVER_TZ, fold=0), naive.replace(tzinfo=SERVER_TZ, fold=1)
    repeat = 0
    if first.utcoffset() != second.utcoffset():
        repeat = 1 if local.utcoffset() == first.utcoffset() else 2
    return Moment(ts, server_clock(ts), (server_date(ts) - server_date(anchor_ts)).days, repeat)
