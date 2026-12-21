"""The attack watcher's reports (no Discord here).

The watcher is a small browser extension on a team member's always-on computer (its own project, in
"Travian nerd/Attack notifier"). Billy never touches Travian: the extension reads the game in the player's own
browser and posts to a Discord webhook in a channel. Each of its messages is readable on its own and ends with
a data line, `-# w1 <base64url JSON>`, which Billy reads here:

  k="atk"  new real attacks (no 0 in the troop row = 20+ units) on one village. Billy answers with each landing
           in server time, worked out from the game's countdown.
  k="st"   the watcher's status message, which it edits after every look. `due` says when the next edit
           should come at the latest; Billy warns in that channel when it is overdue (the computer slept, the
           browser closed, the internet dropped), and again when the watcher is back.

Times in the data are the watcher computer's clock (unix ms). That clock can be off, so Billy measures it
against Discord's own timestamp of the message (`posted` - `s`) and corrects for it when it's more than a
couple of seconds out.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from dataclasses import dataclass, field

from billy import clock, speed

# The data: in a link's address after #w1= (what the watcher sends since 2026-12-06: Discord shows only the link's
# text), or on a last line `-# w1 <data>` (the first watcher version: Discord showed it all).
MARK = re.compile(r"#w1=([A-Za-z0-9_-]{8,})\)|^-# w1 ([A-Za-z0-9_-]{8,})\s*$", re.MULTILINE)
SKEW_OK = 2.0  # seconds: the watcher's clock is trusted when it is this close to Discord's
LATENCY = 0.3  # seconds: about how long a webhook post takes to reach Discord (left in the skew below that)
GRACE = 10 * 60  # seconds past the watcher's own `due` before Billy says it went quiet
META_KEY = "watchers"  # store meta: every watcher's last sign of life, as JSON
MAX_ROWS = 40  # attacks shown in one answer (the watcher sends at most 10 per message)
NAME_MAX = 60


class BadReport(ValueError):
    pass


@dataclass
class Attack:
    kind: str  # "attack" or "raid"
    head: str  # the game's headline: who attacks whom
    in_s: int  # the countdown when the page was read, in seconds
    at: str  # what the game shows as arrival ("at 19:04:59"), as it shows it
    mark: int  # the attack marker colour someone set (0 = none)
    src: tuple[int, int] | None = None  # the attacker's village (x, y)
    seen: float = 0.0  # unix s, watcher clock: the page it was first seen on was read (0: = the report's read)


@dataclass
class Report:
    kind: str  # "atk" | "st"
    watcher: str  # the watcher's label
    account: str
    sent: float  # unix s, the watcher's clock, just before posting
    village: str = ""
    read: float = 0.0  # unix s, the watcher's clock: when the page's countdowns were read (atk)
    world: str = ""  # the game server's address (the attackers' TS memory is kept per server)
    dest: tuple[int, int] | None = None  # the attacked village (x, y)
    clear: float = 0.0  # unix s, watcher clock: the last time this village surely had none of these (0: unknown)
    attacks: list[Attack] = field(default_factory=list)
    ok: bool = True  # st: the watcher can see the game
    why: str = ""  # st: why not
    off: bool = False  # st: the watcher was switched off on purpose (not watching, and no warning wanted)
    due: float = 0.0  # st: unix s, the watcher's clock: the next status edit comes before this


def _text(v, limit: int = NAME_MAX) -> str:
    s = re.sub(r"\s+", " ", str(v or "")).strip()[:limit]
    s = s.replace("`", "'").replace("<", "‹").replace(">", "›")  # no code spans, mentions or timestamps from game text
    return re.sub(r"([\\*_~|])", r"\\\1", s)  # game names show as written, not as Discord formatting


def _xy(x, y) -> tuple[int, int] | None:
    """A map square, or None when it's missing (an older watcher, or a page it couldn't read it from)."""
    if x is None or y is None:
        return None
    return int(_num(x, -400, 400)), int(_num(y, -400, 400))


def _num(v, lo: float, hi: float) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not (lo <= v <= hi):
        raise BadReport(f"number out of range: {v!r}")
    return float(v)


def parse(content: str) -> Report | None:
    """The watcher's data in a message, or None when the message has none (or it is garbled)."""
    found = MARK.findall(content or "")
    if not found:
        return None
    raw = next(a or b for a, b in reversed(found))
    try:
        data = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8"))
        return _report(data)
    except (BadReport, binascii.Error, UnicodeDecodeError, json.JSONDecodeError, TypeError, KeyError, ValueError):
        return None


def _report(d: dict) -> Report:
    if not isinstance(d, dict) or d.get("v") != 1 or d.get("k") not in ("atk", "st"):
        raise BadReport("not a v1 report")
    year_ms = (1.6e12, 4.1e12)  # 2020 .. 2099
    r = Report(kind=d["k"], watcher=_text(d.get("w")) or "watcher", account=_text(d.get("a")),
               sent=_num(d.get("s"), *year_ms) / 1000)
    if r.kind == "atk":
        r.village = _text(d.get("vil")) or "a village"
        r.read = _num(d.get("r"), *year_ms) / 1000
        r.world = str(d.get("h") or "")[:80]
        r.dest = _xy(d.get("vx"), d.get("vy"))
        if d.get("lo") is not None:
            r.clear = _num(d.get("lo"), *year_ms) / 1000
        rows = d.get("x")
        if not isinstance(rows, list) or not rows:
            raise BadReport("no attacks")
        for x in rows[:MAX_ROWS]:
            if not isinstance(x, dict):
                raise BadReport("bad attack")
            r.attacks.append(Attack(kind="raid" if x.get("t") == "raid" else "attack", head=_text(x.get("h"), 120),
                                    in_s=int(_num(x.get("n"), 0, 30 * 86_400)), at=_text(x.get("at"), 40),
                                    mark=int(_num(x.get("m", 0), 0, 9)), src=_xy(x.get("ax"), x.get("ay")),
                                    seen=_num(x["hi"], *year_ms) / 1000 if x.get("hi") is not None else 0.0))
    else:
        r.ok = bool(d.get("ok", True))
        r.why = _text(d.get("why"), 120)
        # `off` since 1.3.0; 1.2.0 said it only in `why`
        r.off = bool(d.get("off")) or (not r.ok and r.why == "switched off")
        r.due = _num(d.get("due"), *year_ms) / 1000
    return r


def skew(report: Report, posted: float) -> float:
    """How far the watcher's clock is behind Discord's (seconds; 0 when it is close enough to trust)."""
    off = posted - report.sent - LATENCY
    return off if abs(off) > SKEW_OK else 0.0


_AT = re.compile(r"(\d{1,2}):(\d{2}):(\d{2})")


GAME_AT_OK = 2  # seconds: the game's arrival clock is used when it is this close to the countdown's landing


def _game_at_offset(at: str, landing: float) -> int | None:
    """How many seconds the game's own arrival clock ("at 01:39:19") is after the landing worked out from the
    countdown (negative: before). None when there is no clock in it."""
    m = _AT.search(at or "")
    if not m:
        return None
    shown = int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])
    lt = clock.server_clock(landing)
    mine = int(lt[0:2]) * 3600 + int(lt[3:5]) * 60 + int(lt[6:8])
    d = (shown - mine) % clock.DAY
    return d - clock.DAY if d > clock.DAY // 2 else d


TS_KEY = "ts_seen"  # store meta: per attacker village, the TS levels its recent attacks allowed
TS_KEEP = 3 * 86_400  # seconds an observation counts (a TS gets upgraded during a round)
TS_MAX = 20  # observations kept per village


def _units(report: Report, rows: list[Attack], lands: list[float], corr: float, ts_seen: dict | None,
           now: float) -> tuple[list[str], str]:
    """The unit line for each attack ('' when it can't be worked out) and a note on the attackers' TS levels.
    ts_seen (store meta TS_KEY, changed in place): {"world|x|y": [[unix s, [levels]], ...]}."""
    if report.dest is None or not report.clear:
        return ["" for _ in rows], ""
    corr_clear = report.clear + corr
    found: list[tuple[str, float, float, float] | None] = []  # (village key, distance, t_min, t_max)
    new_obs: dict[str, list[tuple[int, ...]]] = {}
    for a, land in zip(rows, lands):
        if a.src is None:
            found.append(None)
            continue
        dist = speed.distance(a.src[0], a.src[1], report.dest[0], report.dest[1])
        seen = (a.seen or report.read) + corr
        t_min, t_max = land - seen, land - corr_clear
        k = f"{report.world}|{a.src[0]}|{a.src[1]}"
        found.append((k, dist, t_min, t_max))
        plain = [f for f in speed.fits(dist, t_min, t_max) if f.artefact == 1.0]
        if plain and dist > 20:
            new_obs.setdefault(k, []).append(tuple(sorted({ts for f in plain for ts in f.levels})))
    store = ts_seen if ts_seen is not None else {}
    for k in list(store):  # forget villages not heard from for days (also old rounds' servers)
        try:
            store[k] = [e for e in store[k] if now - e[0] <= TS_KEEP]
        except (TypeError, IndexError):
            store[k] = []
        if not store[k]:
            del store[k]
    likely: dict[str, tuple[int, ...] | None] = {}
    for k in {f[0] for f in found if f}:
        old = [tuple(levels) for t, levels in store.get(k, []) if now - t <= TS_KEEP]
        likely[k] = speed.likely_levels(old + new_obs.get(k, []))
        if k in new_obs:
            store[k] = ([[t, levels] for t, levels in store.get(k, []) if now - t <= TS_KEEP]
                        + [[now, list(levels)] for levels in new_obs[k]])[-TS_MAX:]
    lines = []
    for f in found:
        if f is None:
            lines.append("")
            continue
        k, dist, t_min, t_max = f
        levels = likely.get(k)
        fit = speed.fits(dist, t_min, t_max, levels=levels) if levels else []
        if not fit:
            fit = speed.fits(dist, t_min, t_max)
        lines.append(speed.describe(fit, dist))
    notes = sorted({f"{_coords(k)}: TS {_ts(likely[k])}" for k in likely
                    if likely[k] and len(likely[k]) < len(speed.TS_LEVELS)})
    note = ("Attacker TS from its attacks so far: " + "; ".join(notes)) if notes else ""
    return lines, note


def _coords(key: str) -> str:
    _, x, y = key.rsplit("|", 2)
    return f"({x}|{y})"


def _ts(levels: tuple[int, ...]) -> str:
    return speed._levels(levels).removeprefix("TS ")


def alert(report: Report, posted: float, ts_seen: dict | None = None) -> str:
    """Billy's answer to a report of new attacks: each landing in server time, and the unit speed that fits."""
    corr = skew(report, posted)
    rows = sorted(report.attacks, key=lambda a: a.in_s)
    lands, exact, off_by = [], [], []
    for a in rows:
        t = report.read + corr + a.in_s  # from the countdown: ±1 s
        off = _game_at_offset(a.at, t)
        # the game's own arrival clock is exact to the second: used whenever it agrees with the countdown
        good = off is not None and abs(off) <= GAME_AT_OK
        lands.append(t + off if good else t)
        exact.append(good)
        off_by.append(off is not None and not good)
    units, ts_note = _units(report, rows, lands, corr, ts_seen, posted)
    n_att = sum(a.kind == "attack" for a in rows)
    n_raid = len(rows) - n_att
    what = " + ".join(p for p in (
        f"{n_att} real attack{'s' if n_att != 1 else ''}" if n_att else "",
        f"{n_raid} big raid{'s' if n_raid != 1 else ''}" if n_raid else "") if p)
    who = f" ({report.account})" if report.account else ""
    lines = [f"⚔️ **{what}** on **{report.village}**{who}"]
    for a, t, unit, odd in zip(rows, lands, units, off_by):
        m = clock.moment(t, posted)
        bits = [f"lands **{m.label()}**", a.kind]
        if a.head:
            bits.append(a.head)
        if a.mark:
            bits.append("marked")
        line = "• " + " · ".join(bits)
        if odd:
            line += f" ⚠️ the game shows {a.at}"
        if unit:
            line += f"\n  ↳ speed: {unit}"
        lines.append(line)
    first = clock.server_clock(lands[0])
    if ts_note:
        lines.append(f"-# {ts_note}")
    if report.dest is not None and not report.clear:
        lines.append("-# Unit speed: unknown this time (the watcher hadn't seen this village's list before).")
    if all(exact):
        lines.append(f"-# Server time, the game's own arrival times. To cut: `billy land {first} tt <your travel time>`")
    else:
        lines.append(f"-# Server time{' (some)' if any(exact) else ''} from the game's countdown, ±1 s: check the exact "
                     f"second at the rally point. To cut: `billy land {first} tt <your travel time>`")
    if corr:
        lines.append(f"-# The watcher's computer clock is {abs(corr):.0f} s {'slow' if corr > 0 else 'fast'}: "
                     "I corrected for it.")
    return "\n".join(lines)


# --- is the watcher still there? ---

@dataclass
class Seen:
    channel: int
    name: str  # how Billy names it: "the watcher (NotThePooh)"
    due: float  # unix s, Discord's clock: the next sign of life should come before this
    quiet: bool = False  # Billy said it went quiet (and hasn't said it's back yet)
    ok: bool = True  # its last status: it can see the game


def load(raw: str | None) -> dict[str, Seen]:
    try:
        data = json.loads(raw or "{}")
        return {k: Seen(**v) for k, v in data.items()}
    except (ValueError, TypeError):
        return {}


def dump(seen: dict[str, Seen]) -> str:
    return json.dumps({k: vars(v) for k, v in seen.items()}, sort_keys=True)


def key(report: Report, channel: int) -> str:
    return f"{channel}:{report.watcher.lower()}:{report.account.lower()}"


def label(report: Report) -> str:
    return f"the watcher ({report.account})" if report.account else f"the watcher ({report.watcher})"


def heard(seen: dict[str, Seen], report: Report, channel: int, posted: float) -> str | None:
    """Notes a sign of life (a status edit or an attack report). Returns what Billy should say: that a watcher
    which had gone quiet is back, else None."""
    k = key(report, channel)
    old = seen.get(k)
    corr = skew(report, posted)
    if report.kind == "st":
        due = report.due + corr
        ok = report.ok
    else:  # an attack report: alive, the status edit follows within minutes
        due = max(old.due if old else 0.0, posted + 20 * 60)
        ok = old.ok if old else True
    seen[k] = Seen(channel=channel, name=label(report), due=due, ok=ok)
    if old is None or not old.quiet:
        return None
    # It had gone quiet: say what it is doing now (a status that isn't "watching" is no "back and looking").
    if report.kind == "st" and report.off:
        return f"⏸️ {_cap(label(report))} was switched off. Incoming attacks are NOT being watched."
    if report.kind == "st" and not report.ok:
        return (f"🙈 {_cap(label(report))} is running again but can't see the game: {report.why or 'no reason given'}. "
                "Incoming attacks are NOT being watched.")
    return f"✅ {_cap(label(report))} is back and looking again."


def overdue(seen: dict[str, Seen], now: float, since: float) -> list[tuple[int, str]]:
    """The watchers that went quiet: (channel, message) for each, once. `since`: when Billy started (time he
    was away himself doesn't count against a watcher)."""
    out = []
    for s in seen.values():
        if s.quiet:
            continue
        if now > max(s.due, since) + GRACE:
            s.quiet = True
            out.append((s.channel, f"⚠️ {_cap(s.name)} has gone quiet: its next look was due by "
                                    f"{clock.server_clock(s.due)} (server time). Incoming attacks are NOT being "
                                    "watched. Check the computer (asleep? browser closed? logged out? internet?)."))
    return out


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]
