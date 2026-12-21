"""Billy on Discord: reacts to messages that start with "billy". What to answer is in router.py.

Here: sending replies (never pinging anyone by accident), ⏰ reactions on send plans, edited
messages, delivering reminders reliably, and telling systemd / a health check that Billy is alive.

After a restart (or a reconnect that Discord doesn't replay), Billy catches up: he answers the
"billy ..." messages posted while he was away, applies edits made meanwhile, and syncs the ⏰
reactions on send plans. He also announces new deploys (the auto-deploy state file) in a channel.

With the optional AI (billy/ai.py), a timing message or a chat message is read in two steps: the rules inside
the freeze guard (router.prepare), then the AI outside it (router.finish), with the typing indicator on.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import re
import signal
import time
import types
import weakref
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncIterator, Callable, Iterator

import aiohttp
import discord

from billy import ai as aimod
from billy import autodeploy, clock, sdnotify, watcher
from billy import history as hist
from billy import search as srch
from billy.reminders import _span
from billy.reply import chunks
from billy.router import (
    DEFAULT_LEAD, Ctx, Prepared, Reply, command_kind, finish, is_chat, is_search, make_plan_reminders, needs_ai,
    prepare, route, rules_reply, search_reply,
)
from billy.store import Answered, Plan, Reminder, Store

log = logging.getLogger("billy")

TRIGGER = re.compile(r"^\s*billy\b[\s,:!]*(.*)$", re.IGNORECASE | re.DOTALL)
ALARM = "⏰"
RETRY_WINDOW = 600  # seconds after the first failed attempt that a reminder is retried before it counts as failed
SEND_TIMEOUT = 15  # seconds: a reminder send that hangs longer is retried (Discord was slow or unreachable)
LATE_FLAG = 2  # seconds: a reminder this late says so
NO_PINGS = discord.AllowedMentions.none()
VERSION_FILE = Path(__file__).resolve().parent.parent / "VERSION"
# catching up after a restart
LAST_ALIVE = "last_alive"  # meta key: the last time Billy surely heard from Discord (unix time)
ALIVE_EVERY = 10  # seconds between those marks
CATCHUP_MARGIN = 15  # seconds before the last mark that a catch-up reads from (the mark is up to ALIVE_EVERY old)
CATCHUP_MAX = 1800  # seconds: messages older than this when Billy is back are left alone
CATCHUP_FIRST = 120  # seconds before this process started: where a catch-up reads from when there is no mark yet
CATCHUP_LIMIT = 500  # messages read per channel
LATE_NOTE = 60  # seconds: an answer later than this says when it was asked
CATCHUP_OLDER = 50  # questions from before the window (with sends or reminders to come) re-read for edits
EDIT_MAX_AGE = 2 * 86_400  # seconds: edits of questions older than this are not followed
ROUTING = "routing"  # meta key: the message being read right now. Still there at the next start = it froze Billy
STUCK_NOTE = ("⚠️ I stopped while reading this message (I had to restart), so I'm skipping it in case it's what "
              "stopped me. Please ask again, maybe in other words, and tell my maker if it happens again.")
UPDATES_EVERY = 30  # seconds between looks at the auto-deploy state file
SYNC_ECHO = 60  # seconds: a live ⏰ event this soon after the sync made that same change is not answered again
CATCHUP_HOLD = 60  # seconds at most that reminders which came due while Billy was away wait for the catch-up
# the AI's chat answers see the recent messages in the channel: at most this many, this new, each line this long
CONTEXT_MESSAGES = 10
CONTEXT_AGE = 1800
CONTEXT_CHARS = 300
TYPING_TIMEOUT = 5  # seconds: starting the typing indicator never holds up an answer longer
# meta key: since when Billy has been answering a message or an edit, the oldest still on its way, with the AI or
# without (deploy/autodeploy.sh waits for a quiet moment)
ANSWERING = "answering_since"
ERROR_REPLY = "⚠️ Something went wrong on my side, so I won't guess. Tell my maker."


def _pings(user_ids) -> discord.AllowedMentions:
    return discord.AllowedMentions(users=[discord.Object(u) for u in user_ids], everyone=False, roles=False)


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' if n != 1 else ''}"


def _snowflake(ts: float, high: bool = False) -> int:
    return discord.utils.time_snowflake(datetime.fromtimestamp(ts, timezone.utc), high=high)


async def _aclose(iterator) -> None:
    """Closes an async iterator that was left early (now, not whenever it is garbage collected)."""
    close = getattr(iterator, "aclose", None)
    if close is not None:
        with contextlib.suppress(Exception):
            await close()


_READ_BITS = ("view_channel", "read_message_history")
_THREADS = (discord.ChannelType.public_thread, discord.ChannelType.private_thread, discord.ChannelType.news_thread)
# Discord lets only members who may CONNECT read a voice or stage channel's chat (its docs, Get Channel Messages);
# discord.py's permissions_for keeps view_channel and read_message_history for those who may not
_VOICE = (discord.ChannelType.voice, discord.ChannelType.stage_voice)


def _voice(channel) -> bool:
    return getattr(channel, "type", None) in _VOICE


def _overwrite_channel(channel):
    """The channel whose permission overwrites count: a thread's parent (threads have none of their own)."""
    return getattr(channel, "parent", None) if getattr(channel, "type", None) in _THREADS else channel


# a member Discord says isn't in the server (any more): they can't see any channel there
_GONE = object()


def _role_target(target) -> bool:
    """Is an overwrite's target a role (also one Billy has only as an id)?"""
    return isinstance(target, discord.Role) or getattr(target, "type", None) is discord.Role


def _everyone(target, guild) -> bool:
    return getattr(target, "id", None) == guild.id


# what decides who sees a channel and reads it: two roles alike in these (their own permissions, and their overwrites on
# the channels compared) are alike in every combination, as Discord ORs roles together
_AUDIENCE_BITS = discord.Permissions(view_channel=True, read_message_history=True, connect=True,
                                     administrator=True).value


def _role_kinds(guild, roles: list, overwrites: tuple) -> list:
    """One role of each kind (_AUDIENCE_BITS), for checks over pairs and triples of roles. @everyone, and a role Billy
    can't read like that, is a kind of its own."""
    kinds: dict = {}
    for role in roles:
        try:
            if _everyone(role, guild):
                raise ValueError("@everyone")
            key: tuple = (role.permissions.value & _AUDIENCE_BITS, *(
                tuple(x.value & _AUDIENCE_BITS for x in ows[role].pair()) if role in ows else (0, 0)
                for ows in overwrites))
        except Exception:  # noqa: BLE001 - not sure: a kind of its own
            key = ("role", getattr(role, "id", id(role)))
        kinds.setdefault(key, role)
    return list(kinds.values())


def _with_roles(*roles) -> object:
    """Someone with just these roles (and @everyone), no overwrite of their own: discord.py works out their channel
    permissions like a member's (its Member keeps the role ids in `_roles`)."""
    return types.SimpleNamespace(id=0, _roles=discord.utils.SnowflakeList(sorted({r.id for r in roles})),
                                 is_timed_out=lambda: False)


# what a search never shows (a private thread, even one Billy and the asker are both in) and what holds no messages
_NOT_SEARCHED = (discord.ChannelType.private_thread, discord.ChannelType.category)


def _searchable_channels(guild) -> list:
    """The channels and (cached) threads an in: name can mean."""
    return [*guild.text_channels, *guild.voice_channels, *getattr(guild, "stage_channels", []),
            *getattr(guild, "forums", []), *guild.threads]


def _viewable_by(channel, who) -> bool:
    try:
        return bool(channel.permissions_for(who).view_channel)
    except Exception:  # noqa: BLE001 - not sure: not visible
        return False


def _nsfw(channel) -> bool:
    """Is the channel age-restricted (a thread: its parent)? Not sure: no (the search then leaves such channels out
    by itself, Discord's default)."""
    try:
        base = _overwrite_channel(channel)
        return base is not None and bool(base.is_nsfw())
    except Exception:  # noqa: BLE001
        return False


def _count(value) -> int:
    """A count from Discord's JSON (0 if it's missing or odd)."""
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


class _SearchScope:
    """THE PERMISSIONS CATCH of one `billy search` (a security boundary, never skipped). A hit is shown only when
    ALL of these hold for its channel, decided once per channel:
    1. Billy knows the channel: his cache, else a thread in Discord's answer (its type and parent); an unknown
       channel is never guessed;
    2. it isn't a private thread, even one Billy and the asker are both in;
    3. Billy and the asker can view it and read its history (a thread Billy hasn't cached: its parent, whose
       permissions a public thread has);
    4. everyone who can see the channel the answer goes to can see it too (Billy._same_audience: the rule of
       questions about the past);
    5. it isn't age-restricted, unless the channel the answer goes to is too (only then is Discord asked for such
       channels: include_nsfw).
    The hits it drops are only counted: their text is never shown or logged."""

    def __init__(self, bot: Billy, guild, me, member, where) -> None:
        self.bot, self.guild, self.me, self.member, self.where = bot, guild, me, member, where
        self.known: dict[int, object] = {member.id: member, me.id: me}
        self.decided: dict[int, bool] = {}
        self.nsfw = _nsfw(where)  # asked in an age-restricted channel

    def place(self, cid: int, threads: dict[int, dict]):
        """(the channel whose permissions count, whether it's never shown) or None when Billy doesn't know it."""
        channel = self.guild.get_channel_or_thread(cid)
        if channel is not None:
            return channel, getattr(channel, "type", None) in _NOT_SEARCHED
        thread = threads.get(cid)  # e.g. an archived thread: Discord's answer says what it is
        if thread is None:
            return None
        parent_id = str(thread.get("parent_id") or "")
        parent = self.guild.get_channel(int(parent_id)) if parent_id.isdigit() else None
        if parent is None:
            return None
        return parent, thread.get("type") not in (srch.PUBLIC_THREAD, srch.NEWS_THREAD)  # private, or not a thread

    async def may_show(self, cid: int, threads: dict[int, dict]) -> bool:
        if cid not in self.decided:
            place = self.place(cid, threads)
            ok = False
            if place is not None and not place[1]:
                channel = place[0]
                ok = ((self.nsfw or not _nsfw(channel))
                      and self.bot._readable_by(channel, self.me, self.member)
                      and await self.bot._same_audience(self.guild, self.where, channel, self.known))
            self.decided[cid] = ok
        return self.decided[cid]


class _ChannelRead:
    """How far a channel's history was read for a question about the past."""

    def __init__(self) -> None:
        self.oldest: float | None = None  # the oldest message read
        self.done = False  # read back to the start of the time asked about


class _Sources:
    """What a question about the past reads: (label, channel); the channels left out (their overwrite channel ids)
    because not everyone who sees the answer can see them (asked there, Billy could read them: left_out), or because
    not everyone who can see them may read their older messages (asking there won't help: unquoted; `here` when the
    asking channel itself is one); channels whose archived threads couldn't be listed."""

    def __init__(self) -> None:
        self.sources: list[tuple[str, object]] = []
        self.left_out: set[int] = set()
        self.unquoted: set[int] = set()
        self.here = False
        self.not_read: list[str] = []


def _stamp(m: discord.Message) -> float:
    """When a message got its current text."""
    return (m.edited_at or m.created_at).timestamp()


class Billy(discord.Client):
    def __init__(self, store: Store | None = None, now: Callable[[], float] = time.time,
                 ai: aimod.AI | None = None) -> None:
        intents = discord.Intents.default()
        intents.message_content = True  # needed to read "billy ..." messages
        # a long rate limit raises instead of silently holding a reminder for minutes
        super().__init__(intents=intents, allowed_mentions=NO_PINGS, max_ratelimit_timeout=30)
        self.store = store or Store()
        self.now = now
        self.started = now()
        self.connected = False
        self.connected_since: float | None = None
        self.last_tick = 0.0
        self.last_prune = 0.0
        self.ntp = "unknown"
        self.inflight: set[int] = set()  # reminders being sent right now
        self.delivered: set[int] = set()  # sent, in case marking them done in the DB failed
        # one message is handled at a time: an edit waits until the first answer has been sent
        self._locks: weakref.WeakValueDictionary[int, asyncio.Lock] = weakref.WeakValueDictionary()
        self.version = VERSION_FILE.read_text().strip() if VERSION_FILE.exists() else "dev"
        self.catchup_task: asyncio.Task | None = None
        self._catchups = 0  # catch-ups started and not finished yet: the alive mark waits for them
        self._catchup_lock = asyncio.Lock()  # two reconnects close together: one catch-up after the other
        self.last_catchup = (0, 0, 0)  # the last catch-up: (answered, updated, ⏰ changes)
        self._synced: dict[tuple[int, int], tuple[str, float]] = {}  # (plan message, user) -> what the ⏰ sync did, when
        self._newer: dict[int, discord.Message] = {}  # messages edited live while a catch-up runs: the newest version
        self._away = -math.inf  # the running catch-up's _away_from(): an edit made before it, Billy was up for
        self._stuck = self._stuck_message()  # the message the last run froze on, if any
        # Reminders due before this moment came due while Billy was away: they wait for the catch-up (a new
        # process always catches up once connected; on_ready moves it, the end of the catch-up clears it).
        self.hold_before: float | None = self.started
        self.autodeploy_state = autodeploy.state_path()
        # `billy search`: one request to Discord's search at a time (its rate limit is unknown), and what Billy saw
        # of that search since he started (`billy search stats`)
        self._search_gate = asyncio.Semaphore(1)
        self.search_log = srch.SearchLog()
        # the optional AI: set up when ANTHROPIC_API_KEY is in the environment (never logged)
        self.ai = ai if ai is not None else aimod.from_env(self.store, now=now)
        # Messages waiting for the AI right now: id -> (posted, waiting since). The alive mark never moves past
        # the oldest of them, so if Billy stops meanwhile (a deploy, a crash) the catch-up answers it.
        self._answering: dict[int, tuple[float, float]] = {}
        self._note_answering()  # a note left by a run that stopped mid-answer is stale now
        self._stopping = False  # systemd is stopping Billy (SIGTERM): _stop
        self._main_task: asyncio.Task | None = None  # discord.py's own (login, the gateway): never cut off by _stop

    async def setup_hook(self) -> None:
        self._main_task = asyncio.current_task()  # run() -> start() -> login() -> setup_hook()
        try:  # systemd stops Billy with SIGTERM, which would end Python at once (nothing unwinds)
            self.loop.add_signal_handler(signal.SIGTERM, self._stop)
        except (NotImplementedError, RuntimeError, ValueError):  # Windows, or not the main thread (tests)
            pass
        self.loop.create_task(self._reminder_loop())
        self.loop.create_task(self._watchdog_loop())
        self.loop.create_task(self._ntp_loop())
        self.loop.create_task(self._alive_loop())
        self.loop.create_task(self._updates_loop())
        self.loop.create_task(self._watcher_loop())
        if os.environ.get("HEALTHCHECK_URL"):
            self.loop.create_task(self._heartbeat_loop(os.environ["HEALTHCHECK_URL"]))
        self._count_search_rate_limits()
        sdnotify.notify("READY=1")

    async def on_ready(self) -> None:
        away = self._away_from()  # read before anything moves the alive mark
        start = self._catch_up_start(self.now(), away)
        self.connected = True
        self.connected_since = self.now()
        log.info("Logged in as %s (id %s) in %d server(s), version %s", self.user, self.user.id if self.user else "?",
                 len(self.guilds), self.version)
        # A fresh session: Discord doesn't replay what happened while I was away (a resumed session
        # does, so on_resumed needs nothing). In the background, so on_ready isn't held up.
        self._catchups += 1
        self.hold_before = self.connected_since
        self.catchup_task = asyncio.get_running_loop().create_task(self._catch_up(start, self.connected_since, away))

    async def on_resumed(self) -> None:
        self.connected = True
        log.info("Gateway session resumed")

    def _stop(self) -> None:
        """SIGTERM (systemd stopping or restarting Billy): stop as the old kill did, but cleanly. Everything still
        running (answers, edits, a catch-up, reminders, AI calls) is cut off FIRST, before close() closes the
        connection under it: what was cut off is never recorded as done (its row stays as it was, and the next
        start redoes it), and an AI call cut off is booked (AI._run: 'cancelled', at its input cost). From here on
        no alive mark is written: the last one (at most ALIVE_EVERY old, never past a message still being
        answered) stays, so the next catch-up reads what was being answered. A second signal changes nothing."""
        if self._stopping or self.is_closed():
            return
        log.info("Stopping (SIGTERM)")
        self._stopping = True
        self.connected = False
        spared = {self._main_task, asyncio.current_task()}  # discord.py's own task closes the gateway
        for task in asyncio.all_tasks():
            if task not in spared:
                task.cancel()
        asyncio.get_running_loop().create_task(self.close())  # self.loop: gone once close() has run

    async def close(self) -> None:
        # No alive mark here: an answer may still be on its way (its message no longer holds the mark back), and a
        # mark now would let the next catch-up start after it. The periodic one is at most ALIVE_EVERY old.
        self.connected = False
        await super().close()

    async def on_disconnect(self) -> None:
        if self.connected:
            log.warning("Disconnected from Discord (reconnecting)")
        self.connected = False

    def latency_ms(self) -> int | None:
        lat = self.latency  # NaN before the first heartbeat, inf while disconnected
        return round(lat * 1000) if math.isfinite(lat) else None

    # ------------------------------------------------------------------ health
    async def _watchdog_loop(self) -> None:
        """Runs on the event loop: if the loop freezes, these pings stop and systemd restarts Billy."""
        interval = sdnotify.watchdog_interval()
        if interval is None:
            return
        while not self.is_closed():
            sdnotify.notify("WATCHDOG=1")
            await asyncio.sleep(interval)

    async def _heartbeat_loop(self, url: str) -> None:
        """Ping an external dead-man's switch (e.g. healthchecks.io) while Billy is connected and delivering."""
        await self.wait_until_ready()
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            while not self.is_closed():
                if self.connected and self.latency_ms() is not None and self.now() - self.last_tick < 30:
                    try:
                        async with session.get(url) as resp:
                            await resp.read()
                    except Exception as e:  # noqa: BLE001 - never let the heartbeat kill anything
                        log.warning("Health check ping failed: %s", e)
                await asyncio.sleep(60)

    async def _ntp_loop(self) -> None:
        """Is the VPS clock synced? Checked in the background, so `billy status` never waits for it."""
        while not self.is_closed():
            self.ntp = await self._ntp_state()
            await asyncio.sleep(600)

    @staticmethod
    async def _ntp_state() -> str:
        if os.path.exists("/run/systemd/timesync/synchronized"):  # systemd-timesyncd says so
            return "yes"
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                "timedatectl", "show", "-p", "NTPSynchronized", "--value",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await asyncio.wait_for(proc.communicate(), 5)
            return out.decode().strip() or "unknown"
        except Exception:  # noqa: BLE001
            if proc is not None and proc.returncode is None:
                proc.kill()
            return "unknown"

    def status_text(self) -> str:
        now = self.now()
        counts = self.store.counts()
        pending = int(counts.get("0", 0))
        nxt = self.store.db.execute("SELECT MIN(due_ts) FROM reminders WHERE done = 0").fetchone()[0]
        failed = self.store.db.execute(
            "SELECT COUNT(*) FROM reminders WHERE done = 3 AND due_ts > ?", (now - 86_400,)
        ).fetchone()[0]
        sync = {"yes": "✅ synced", "no": "⚠️ NOT synced"}.get(self.ntp, "unknown")
        ms = self.latency_ms()
        lines = [
            f"🟢 **Billy** `{self.version}` • up {clock.relative(self.started, now).replace(' ago', '')}"
            + (f" • connected {clock.relative(self.connected_since, now)}" if self.connected_since else "")
            + (f" • {ms} ms" if ms is not None else "")
            + ("" if self.connected else " • ⚠️ reconnecting to Discord"),
            f"⏰ {_plural(pending, 'reminder')} pending"
            + (f", next <t:{int(nxt)}:R> at **{clock.server_clock(nxt)}**" if nxt else "")
            + (f" • ⚠️ {failed} failed in the last 24 h (`billy reminders`)" if failed else ""),
            f"🕐 Server time **{clock.server_clock(now)}** • server clock {sync}"
            + (" • ⚠️ the VPS needs a reboot for updates" if os.path.exists("/var/run/reboot-required") else ""),
        ]
        if any(self.last_catchup):
            lines.append(self._catchup_text(*self.last_catchup))
        lines.append(autodeploy.status_line(self.autodeploy_state, now))
        lines.append(self.ai.status_line())
        if now - self.last_tick > 10:
            lines.append("⚠️ My reminder loop hasn't run for a while. Tell my maker.")
        return "\n".join(lines)

    @staticmethod
    def _catchup_text(answered: int, updated: int, alarms: int) -> str:
        parts = [p for p in (
            f"answered {_plural(answered, 'message')}" if answered else "",
            f"updated {_plural(updated, 'answer')} for edits" if updated else "",
            _plural(alarms, "⏰ change") if alarms else "",
        ) if p]
        done = ", ".join(parts[:-1]) + " and " + parts[-1] if len(parts) > 1 else parts[0]
        return f"↩️ Last (re)start: {done} from while I was away"

    # ------------------------------------------------------------------ reminders
    async def _reminder_loop(self) -> None:
        await self.wait_until_ready()
        while not self.is_closed():
            try:
                now = self.now()
                self.last_tick = now
                if now - self.last_prune > 86_400:
                    self.last_prune = now
                    self.store.prune(now)
                due = self._due_now(now)
                by_channel: dict[int, list[Reminder]] = defaultdict(list)
                for r in due:
                    by_channel[r.channel_id].append(r)
                for channel_id, batch in by_channel.items():
                    self.inflight.update(r.id for r in batch)
                    # channels in parallel: one slow channel (or a rate limit) doesn't hold up the others
                    self.loop.create_task(self._deliver(channel_id, batch))
            except Exception:
                log.exception("Reminder loop error")
            await asyncio.sleep(1 - (time.time() % 1) + 0.01)  # wake just after each whole second

    def _due_now(self, now: float) -> list[Reminder]:
        return [r for r in self.store.due_reminders(now)
                if r.id not in self.inflight and r.id not in self.delivered and not self._held(r, now)]

    def _held(self, r: Reminder, now: float) -> bool:
        """A reminder that came due while Billy was away waits until the catch-up has applied the edits
        and ⏰ removals made meanwhile: it may be for an old send time, or cancelled. It is late already,
        so a few seconds more do no harm (at most CATCHUP_HOLD). Reminders that come due now go out on time."""
        since = self.hold_before
        return since is not None and r.due_ts < since and now - since < CATCHUP_HOLD

    @staticmethod
    def _entries(batch: list[Reminder], now: float) -> list[tuple[str, list[Reminder]]]:
        """One line per distinct reminder. The same send at the same moment, asked for by several people
        (two ⏰ on one plan), is one line that pings all of them."""
        groups: dict[tuple, list[Reminder]] = {}
        for r in batch:
            key = (r.text, round(r.anchor_ts) if r.anchor_ts else None, r.detail, round(r.due_ts))
            groups.setdefault(key, []).append(r)
        out = []
        for rs in groups.values():
            r0 = rs[0]
            pings = " ".join(f"<@{t}>" for t in dict.fromkeys(t for r in rs for t in r.targets))
            line = f"⏰ {pings} **{r0.text}**"
            if r0.anchor_ts:
                line += f" (<t:{int(r0.anchor_ts)}:R>)"
            late = now - min(r.due_ts for r in rs)
            if late >= LATE_FLAG:
                line += f" ⚠️ **{int(late)} s late**" + (" (I was offline)" if late > 120 else "")
            meta = ", ".join(f"#{r.id}" for r in rs) + " from " + ", ".join(dict.fromkeys(f"<@{r.author_id}>" for r in rs))
            if r0.detail:
                meta = f"{r0.detail} • {meta}"
            out.append((f"{line}\n-# {meta}", rs))
        return out

    @classmethod
    def _format(cls, batch: list[Reminder], now: float) -> str:
        return "\n".join(text for text, _ in cls._entries(batch, now))

    @staticmethod
    def _pack(entries: list[tuple[str, list[Reminder]]], limit: int = 1990) -> list[tuple[str, list[Reminder]]]:
        """Entries into Discord-sized messages, never splitting one reminder across two messages."""
        packs: list[tuple[str, list[Reminder]]] = []
        text, rs = "", []
        for t, r in entries:
            if text and len(text) + 1 + len(t) > limit:
                packs.append((text, rs))
                text, rs = "", []
            text = f"{text}\n{t}" if text else t
            rs = rs + r
        if text:
            packs.append((text, rs))
        return packs

    async def _deliver(self, channel_id: int, batch: list[Reminder]) -> None:
        """All reminders due in one channel: as few messages as possible, so none waits behind a rate
        limit. Each message's reminders are marked delivered as soon as it is posted, so a failure on a
        later message never re-sends (or fails) the ones already out."""
        done: set[int] = set()
        try:
            channel = self.get_channel(channel_id) or await asyncio.wait_for(self.fetch_channel(channel_id), SEND_TIMEOUT)
            for text, rs in self._pack(self._entries(batch, self.now())):
                allowed = _pings(sorted({t for r in rs for t in r.targets}))
                first: discord.Message | None = None
                for part in chunks(text):
                    msg = await asyncio.wait_for(channel.send(part, allowed_mentions=allowed), SEND_TIMEOUT)  # type: ignore[union-attr]
                    first = first or msg
                posted = self.now()
                for r in rs:
                    self.delivered.add(r.id)
                    done.add(r.id)
                    log.info("Delivered reminder #%s in %s: due %s, posted %+.2f s", r.id, channel_id,
                             clock.server_clock(r.due_ts), posted - r.due_ts)
                    try:
                        self.store.mark_done(r.id, posted, first.id if first else None)
                    except Exception:
                        log.exception("Could not mark reminder %s done (it won't be sent again)", r.id)
        except Exception as e:  # noqa: BLE001
            left = [r for r in batch if r.id not in done]
            if left:
                await self._failed(left, e)
        finally:
            self.inflight.difference_update(r.id for r in batch)

    async def _failed(self, batch: list[Reminder], e: Exception) -> None:
        permanent = isinstance(e, (discord.Forbidden, discord.NotFound)) or (
            isinstance(e, discord.HTTPException) and 400 <= e.status < 500 and e.status != 429
        )
        reason = {discord.Forbidden: "missing permission", discord.NotFound: "channel not found"}.get(type(e)) or (
            str(e)[:120] or type(e).__name__
        )
        now = self.now()
        gave_up = []
        for r in batch:
            # retried for RETRY_WINDOW from the first failure (not from the due time: reminders that came
            # due while Billy was offline get the same chances)
            if permanent or now - max(r.due_ts, r.first_fail_ts or now) > RETRY_WINDOW:
                log.error("Reminder #%s failed for good: %s", r.id, reason)
                self.store.mark_failed(r.id, reason)
                gave_up.append(r)
            else:
                wait = min(60, 2 ** (r.attempts + 1))
                log.warning("Reminder #%s not delivered (%s); retrying in %s s", r.id, reason, wait)
                self.store.mark_retry(r.id, now + wait, reason, now)
        if gave_up:
            await self._tell_failure(gave_up, reason)

    async def _tell_failure(self, rs: list[Reminder], reason: str) -> None:
        """Reminders that couldn't be delivered are never silent: say so (once) where Billy can still post."""
        r0 = rs[0]
        guild = self.get_guild(r0.guild_id)
        candidates: list = []
        if guild is not None:
            if guild.system_channel is not None:
                candidates.append(guild.system_channel)
            me = guild.me
            for c in guild.text_channels:
                try:
                    if me is not None and c.permissions_for(me).send_messages:
                        candidates.append(c)
                except Exception:  # noqa: BLE001
                    continue
        ids = ", ".join(f"#{r.id}" for r in rs)
        lines = [f"⚠️ I couldn't deliver {'reminder' if len(rs) == 1 else 'reminders'} {ids} in <#{r0.channel_id}> ({reason}):"]
        lines += [f"{' '.join(f'<@{t}>' for t in r.targets)}: **{r.text}**" for r in rs]
        allowed = _pings(sorted({t for r in rs for t in r.targets}))
        for c in candidates:
            if c.id == r0.channel_id:
                continue
            try:
                for part in chunks("\n".join(lines)):
                    await asyncio.wait_for(c.send(part, allowed_mentions=allowed), SEND_TIMEOUT)
                return
            except Exception:  # noqa: BLE001
                continue
        log.error("Could not tell anyone that reminders %s failed", ids)

    # ------------------------------------------------------------------ messages
    def _lock(self, message_id: int) -> asyncio.Lock:
        lock = self._locks.get(message_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[message_id] = lock
        return lock

    def _ctx(self, message: discord.Message, asked_ts: float | None = None) -> Ctx:
        plan = None
        ref = message.reference
        if ref is not None and ref.message_id:
            plan = self.store.plan_by_message(ref.message_id)
        return Ctx(
            now=self.now(),
            author_id=message.author.id,
            author_name=message.author.display_name,
            guild_id=message.guild.id if message.guild else None,
            channel_id=message.channel.id,
            message_id=message.id,
            store=self.store,
            latency_ms=self.latency_ms(),
            status=self.status_text,
            reply_plan=plan,
            asked_ts=asked_ts,
            ai=self.ai,
            clock=self.now,
            guard=self._freeze_guard(message.id),
        )

    def _freeze_guard(self, message_id: int) -> Callable[[], contextlib.AbstractContextManager[None]]:
        """The freeze guard (see _routing) as a context manager, for the rule work router.finish() does after
        the AI. It never holds an await: the AI calls stay outside it."""

        @contextlib.contextmanager
        def guard() -> Iterator[None]:
            self._routing(message_id)
            try:
                yield
            finally:
                self._routing(None)

        return guard

    def _route(self, message: discord.Message, text: str, asked_ts: float | None = None) -> Reply:
        """The rules' answer. asked_ts: when the message was posted (or edited), for a message answered late
        after a restart."""
        self._routing(message.id)
        try:
            return route(text, self._ctx(message, asked_ts))
        except Exception:
            log.exception("Failed on message: %r", message.content)
            return Reply(ERROR_REPLY, "error", "asks")
        finally:
            self._routing(None)

    def _prepare(self, message: discord.Message, text: str, asked_ts: float | None = None) -> Reply | tuple[Prepared, Ctx]:
        """The rule-based part, inside the freeze guard: the answer, or (what the rules read, the Ctx) when the
        AI is to have a look."""
        if not self.ai.configured:
            return self._route(message, text, asked_ts)
        self._routing(message.id)
        try:
            ctx = self._ctx(message, asked_ts)
            prepared = prepare(text, ctx)
            if not needs_ai(prepared) or not self.ai.available():
                return rules_reply(prepared, ctx)
            return prepared, ctx
        except Exception:
            log.exception("Failed on message: %r", message.content)
            return Reply(ERROR_REPLY, "error", "asks")
        finally:
            self._routing(None)

    async def _reply(self, message: discord.Message, text: str, asked_ts: float | None = None) -> Reply:
        """The answer: the rules (inside the freeze guard), then the AI (outside it, typing meanwhile)."""
        if is_search(text):  # Discord's search, not the AI: whatever the AI's state
            return await self._search_reply(message, text, asked_ts)
        first = self._prepare(message, text, asked_ts)
        if isinstance(first, Reply):
            return first
        prepared, ctx = first
        with self._waiting_for_ai(message):
            async with self._typing(message.channel):
                try:
                    return await finish(prepared, ctx, self.ai, lambda: self._recent(message),
                                        lambda hours, c: self._read_history(message, hours, c))
                except Exception:  # noqa: BLE001 - finish() falls back itself; this is the last safety net
                    log.exception("The AI step failed on message %s", message.id)
        try:
            return rules_reply(prepared, ctx)
        except Exception:
            log.exception("Failed on message: %r", message.content)
            return Reply(ERROR_REPLY, "error", "asks")

    async def _search_reply(self, message: discord.Message, text: str, asked_ts: float | None = None) -> Reply:
        """`billy search`: read by the rules (inside the freeze guard), then Discord's search (outside it, typing
        meanwhile). It sets no reminders and makes no send plan."""
        self._routing(message.id)
        try:
            ctx = self._ctx(message, asked_ts)
            prepared = prepare(text, ctx)
            if prepared.mode != "search":  # the usage text, an ask, or too long
                return rules_reply(prepared, ctx)
        except Exception:
            log.exception("Failed on message: %r", message.content)
            return Reply(ERROR_REPLY, "error", "asks")
        finally:
            self._routing(None)
        # an answer in progress across an await, as while the AI reads: the alive mark stays before the message
        # (a restart meanwhile answers it in the catch-up) and auto-deploy waits
        with self._waiting_for_ai(message):
            async with self._typing(message.channel):
                try:
                    return await search_reply(prepared, ctx, lambda q, c: self._search(message, q, c))
                except Exception:  # noqa: BLE001 - search_reply answers its failures itself; this is the last net
                    log.exception("The search failed on message %s", message.id)
                    return Reply(srch.BROKEN, "search")

    def _kind(self, message: discord.Message, text: str) -> str | None:
        """router.command_kind() inside the freeze guard (its reminder parsing is regex work too)."""
        self._routing(message.id)
        try:
            return command_kind(text)
        except Exception:
            log.exception("Failed on message: %r", message.content)
            return "error"  # handled like a command: _route() answers it after the edit's clean-up
        finally:
            self._routing(None)

    @contextlib.contextmanager
    def _waiting_for_ai(self, message: discord.Message) -> Iterator[None]:
        """While a message is being answered across an await (the AI reads it, Discord's search, the answer on its
        way): noted, so the alive mark stays before it (if Billy stops meanwhile, the catch-up answers it) and
        auto-deploy waits. The outermost one counts: _answer holds it until the answer's ids are saved."""
        if message.id in self._answering:
            yield
            return
        self._answering[message.id] = (message.created_at.timestamp(), self.now())
        self._note_answering()
        try:
            yield
        finally:
            self._answering.pop(message.id, None)
            self._note_answering()

    def _note_answering(self) -> None:
        try:
            if self._answering:
                self.store.set_meta(ANSWERING, f"{min(since for _, since in self._answering.values()):.3f}")
            else:
                self.store.del_meta(ANSWERING)
        except Exception:  # noqa: BLE001 - never stops an answer
            log.exception("Could not note the message waiting for the AI")

    @contextlib.asynccontextmanager
    async def _typing(self, channel) -> AsyncIterator[None]:
        """'Billy is typing...' while the AI reads. Any trouble with it is ignored: it never stops an answer."""
        typing = None
        try:
            typing = channel.typing()
            await asyncio.wait_for(typing.__aenter__(), TYPING_TIMEOUT)
        except Exception:  # noqa: BLE001 - no permission, Discord trouble, a timeout: no typing indicator
            typing = None
        try:
            yield
        finally:
            if typing is not None:
                try:
                    await typing.__aexit__(None, None, None)
                except Exception:  # noqa: BLE001
                    pass

    async def _recent(self, message: discord.Message) -> list[str]:
        """The channel's last messages before this one (at most CONTEXT_AGE older), oldest first, as
        'Name: text' lines: what the AI sees of the conversation for a chat answer."""
        lines: list[str] = []
        try:
            since = message.created_at.timestamp() - CONTEXT_AGE
            me = self.user.id if self.user else None
            history = message.channel.history(limit=CONTEXT_MESSAGES, before=message)
            async for m in history:
                if m.created_at.timestamp() < since:
                    break
                text = " ".join((getattr(m, "clean_content", None) or m.content or "").split())
                if not text:
                    continue  # only an image or an embed
                own = m.author.id == me  # marked as in the history log: nobody else can pass for Billy
                name = hist.who(m.author.display_name, own=own, bot=not own and bool(getattr(m.author, "bot", False)))
                lines.append(f"{name}: {text}"[:CONTEXT_CHARS])
            if hasattr(history, "aclose"):
                await history.aclose()  # left early: close it now, not whenever it's garbage collected
        except Exception as e:  # noqa: BLE001 - no history access: the AI answers without it
            log.warning("Could not read the recent messages in channel %s: %s", getattr(message.channel, "id", "?"),
                        type(e).__name__)
        lines.reverse()
        return lines

    # --- the chat history, for questions about the past (router.HistoryProvider)
    async def _read_history(self, message: discord.Message, hours: int, ctx: Ctx) -> hist.History:
        """The log of the last `hours` before `message` from every channel that BOTH Billy and the asking player
        can view and read the history of, and that everyone who sees the answer (in the channel it was asked in)
        can see too: text channels, voice channels' chats, threads and forum posts (active ones, and public ones
        archived within that time), never private threads. The question itself isn't in it. Over the limits the
        newest messages are kept; after READ_TIMEOUT s what was read is used. A channel read only part-way (its
        limit, an error, no time left) cuts the whole log to the window it covers; channels nothing could be read
        from are named. Raises history.HistoryError(why) when it can't read."""
        guild = message.guild
        if guild is None:
            raise hist.HistoryError("this isn't a server channel")
        me = guild.me
        if me is None:
            raise hist.HistoryError("I couldn't check which channels I can see")
        member = await self._asker(guild, message.author)
        end = message.created_at.timestamp()
        since = end - max(1, min(hist.MAX_HOURS, int(hours))) * 3600
        after = discord.Object(_snowflake(since) - 1)
        me_id = self.user.id if self.user else me.id
        sections: list[tuple[str, list[hist.Line]]] = []
        reads: list[_ChannelRead] = []  # how far each section's channel was read
        replies: list[tuple[hist.Line, int]] = []  # lines that reply to a message not in Discord's answer
        names: dict[int, str] = {}  # message id -> author's name, for those
        found = _Sources()
        gate = asyncio.Semaphore(hist.PARALLEL)

        async def read(channel, lines: list[hist.Line], progress: _ChannelRead) -> None:
            async with gate:
                count = 0
                messages = None
                try:
                    messages = channel.history(limit=hist.MAX_PER_CHANNEL + 1, before=message, after=after,
                                               oldest_first=False)  # newest first: a cut keeps the newest
                    async for m in messages:
                        count += 1
                        if count > hist.MAX_PER_CHANNEL:
                            break  # more than the limit: read back to progress.oldest only
                        progress.oldest = m.created_at.timestamp()
                        line = self._history_line(m, me_id, names, replies)
                        if line is not None:
                            lines.append(line)
                    else:
                        progress.done = True
                except Exception as e:  # noqa: BLE001 - read back to progress.oldest only (or not at all)
                    log.warning("Could not read channel %s for a history question: %s", getattr(channel, "id", "?"),
                                type(e).__name__)
                finally:
                    await _aclose(messages)

        async def read_all() -> None:
            await self._history_sources(guild, me, member, message.channel, since, gate, found)
            jobs = []
            for label, channel in found.sources:
                lines: list[hist.Line] = []
                progress = _ChannelRead()
                sections.append((label, lines))
                reads.append(progress)
                jobs.append((getattr(channel, "last_message_id", None) or 0, channel, lines, progress))
            jobs.sort(key=lambda j: j[0], reverse=True)  # the busiest channels first, in case time runs out
            await asyncio.gather(*(read(channel, lines, progress) for _, channel, lines, progress in jobs))

        late = False
        try:
            await asyncio.wait_for(read_all(), hist.READ_TIMEOUT)
        except asyncio.TimeoutError:
            late = True
            log.warning("Reading the chat history for message %s took over %s s; using what was read",
                        message.id, hist.READ_TIMEOUT)
        for line, ref in replies:
            if line.reply_to is None and ref in names:
                line.reply_to = names[ref]
        # Read only part-way: the log is cut to the window that channel covers. Nothing read at all: named.
        floor = max((r.oldest for r in reads if not r.done and r.oldest is not None), default=None)
        not_read = [label for (label, _), r in zip(sections, reads) if not r.done and r.oldest is None]
        not_read += found.not_read
        if not any(lines for _, lines in sections) and (late or not_read):
            raise hist.HistoryError("reading the channels took too long" if late
                                    else "Discord wouldn't let me read the channels")
        return hist.build(sections, start=since, end=end, floor=floor, not_read=not_read, left_out=len(found.left_out),
                          unquoted=len(found.unquoted) - found.here, here_unquoted=found.here)

    async def _asker(self, guild: discord.Guild, author) -> discord.Member:
        """The asking player as a server member (whose channel permissions count)."""
        if isinstance(author, discord.Member):
            return author
        member = guild.get_member(author.id)
        if member is not None:
            return member
        try:
            return await asyncio.wait_for(guild.fetch_member(author.id), 10)
        except Exception as e:  # noqa: BLE001 - without knowing what they can see, nothing is read
            log.warning("Could not fetch member %s for a history question: %s", author.id, type(e).__name__)
            raise hist.HistoryError("I couldn't check which channels you can see") from None

    @staticmethod
    def _readable_by(channel, *who) -> bool:
        """Can every one of `who` view the channel and read its history (a voice or stage channel's chat: also
        connect to it)?"""
        try:
            voice = _voice(channel)
            for w in who:
                p = channel.permissions_for(w)
                if not (p.view_channel and p.read_message_history and (not voice or p.connect)):
                    return False
            return True
        except Exception:  # noqa: BLE001 - not sure: not read
            return False

    async def _member(self, guild: discord.Guild, user_id: int, known: dict[int, object]):
        """A server member by id (cached, else fetched); _GONE when Discord says they aren't in the server (an
        overwrite of theirs stays behind when they leave); None when Billy can't tell."""
        if user_id not in known:
            m = guild.get_member(user_id)
            if m is None:
                try:
                    m = await asyncio.wait_for(guild.fetch_member(user_id), 10)
                except discord.NotFound:  # Unknown Member: not in the server, so they can't see any channel
                    m = _GONE
                except Exception as e:  # noqa: BLE001
                    log.warning("Could not fetch member %s for a history question: %s", user_id, type(e).__name__)
                    m = None
            known[user_id] = m
        return known[user_id]

    async def _same_audience(self, guild: discord.Guild, where, channel, known: dict[int, object]) -> bool:
        """Can everyone who can view `where` (the answer goes there) also view `channel` and read its history?
        If not, what was said in `channel` would reach people who can't see it. Billy can't list the members
        (no members intent), so it's worked out from the permissions, and anything unsure counts as no:
        - every role on its own (someone with only that role and @everyone) who sees `where` must see `channel`;
        - a role that denies `channel` can be one more role of someone who sees `where` through another role:
          every such pair of roles is checked too (that covers any number of roles: an allow from one role
          beats another role's deny, so the pair with the role that lets them see `where` decides);
        - every member with an overwrite of their own on either channel is checked as themselves (one Discord says
          has left the server sees nothing, so an overwrite they left behind doesn't count).
        Threads have their parent's permissions. The same channel is no exception: someone who may view `where` but
        not read its history must not get its older messages quoted there. Reading a voice or stage channel's chat
        also takes connecting to it (_readable_by), so a role denied that there counts like one denied the history.
        And only those who may connect see an answer posted in such a chat: they are its audience. Two roles can
        give that between them (one lets them view the channel, the other connect), so there every pair of roles,
        each with or without a role that denies `channel`, is checked too (one role of each kind: _role_kinds)."""
        a, c = _overwrite_channel(where), _overwrite_channel(channel)
        if a is None or c is None:
            return False
        voice = _voice(a)

        def sees(who) -> bool:
            """Does `who` see an answer posted in `where`?"""
            p = a.permissions_for(who)
            return bool(p.view_channel and (not voice or p.connect))

        try:
            roles = list(guild.roles)
            for role in roles:
                if sees(role) and not self._readable_by(c, role):
                    return False
            a_overwrites, c_overwrites = a.overwrites, c.overwrites
            targets = [*a_overwrites, *c_overwrites]
            if any(_role_target(t) and t not in roles for t in targets):
                return False  # a role Billy doesn't know
            bits = (*_READ_BITS, "connect") if _voice(c) else _READ_BITS
            deniers = [t for t, ow in c_overwrites.items() if _role_target(t) and not _everyone(t, guild)
                       and any(getattr(ow, bit) is False for bit in bits)]
            if voice:
                kinds = _role_kinds(guild, roles, (a_overwrites, c_overwrites))
                combos = [(x, y, d) for i, x in enumerate(kinds) for y in kinds[i:] for d in [None, *deniers]]
            else:
                combos = [(role, denier) for denier in deniers for role in roles]
            for combo in combos:
                who = _with_roles(*(r for r in combo if r is not None))
                if sees(who) and not self._readable_by(c, who):
                    return False
            for uid in dict.fromkeys(t.id for t in targets if not _role_target(t)):
                m = await self._member(guild, uid, known)
                if m is _GONE:
                    continue
                if m is None or (sees(m) and not self._readable_by(c, m)):
                    return False
            return True
        except Exception:  # noqa: BLE001 - not sure: left out
            log.exception("Could not compare who can see channels %s and %s", getattr(a, "id", "?"), getattr(c, "id", "?"))
            return False

    async def _history_sources(self, guild: discord.Guild, me: discord.Member, member: discord.Member, where,
                               since: float, gate: asyncio.Semaphore, found: _Sources) -> None:
        """Fills `found`: (label, channel) for every channel both can read that may have messages since `since`
        and whose readers include everyone who sees `where`; the channels left out for that; the channels whose
        archived threads couldn't be listed. Age-restricted channels only when `where` is one too (as the search)."""
        known: dict[int, object] = {member.id: member, me.id: me}
        audience: dict[int, bool] = {}  # overwrite channel id -> everyone who sees `where` sees it
        nsfw = _nsfw(where)
        here = getattr(_overwrite_channel(where), "id", None)

        def readable(channel) -> bool:
            return (nsfw or not _nsfw(channel)) and self._readable_by(channel, me, member)

        async def shown(channel) -> bool:
            base = _overwrite_channel(channel)
            key = base.id if base is not None else -1
            if key not in audience:
                ok = audience[key] = await self._same_audience(guild, where, channel, known)
                if ok:
                    pass
                elif base is not None and (key == here or not await self._same_audience(guild, channel, channel, known)):
                    # not everyone who can see it may read its older messages: "ask me there" wouldn't help
                    found.unquoted.add(key)
                    found.here = found.here or key == here
                else:
                    found.left_out.add(key)
            return audience[key]

        def recent(channel) -> bool:
            last = getattr(channel, "last_message_id", None)
            return not last or discord.utils.snowflake_time(last).timestamp() >= since

        def thread_label(thread, parent=None) -> str:
            parent = getattr(thread, "parent", None) or parent
            return f"#{parent.name if parent is not None else '?'} > {thread.name}"

        def private(thread) -> bool:
            return getattr(thread, "type", None) == discord.ChannelType.private_thread

        seen: set[int] = set()
        for channel in [*guild.text_channels, *guild.voice_channels]:
            if readable(channel) and recent(channel) and await shown(channel):
                found.sources.append((f"#{channel.name}", channel))
                seen.add(channel.id)
        for thread in guild.threads:  # active threads and forum posts
            if not private(thread) and readable(thread) and recent(thread) and await shown(thread):
                found.sources.append((thread_label(thread), thread))
                seen.add(thread.id)
        parents = [c for c in [*guild.text_channels, *getattr(guild, "forums", [])]
                   if readable(c) and await shown(c)]

        async def archived(parent) -> list[tuple[str, object]]:
            got: list[tuple[str, object]] = []
            async with gate:
                threads = None
                try:
                    # public ones: a text channel's default, and all a forum has (it takes no `private`)
                    threads = parent.archived_threads(limit=50)
                    async for thread in threads:
                        stamp = getattr(thread, "archive_timestamp", None)
                        if stamp is not None and stamp.timestamp() < since:
                            break  # newest archived first: the rest were archived before the time asked about
                        if thread.id in seen or private(thread) or not self._readable_by(thread, me, member):
                            continue
                        got.append((thread_label(thread, parent), thread))
                except Exception as e:  # noqa: BLE001 - named in the log: its archived threads couldn't be read
                    log.warning("Could not list archived threads in channel %s: %s", getattr(parent, "id", "?"),
                                type(e).__name__)
                    found.not_read.append(f"#{parent.name} (archived threads)")
                finally:
                    await _aclose(threads)
            return got

        for got in await asyncio.gather(*(archived(p) for p in parents)):
            for label, thread in got:
                if thread.id not in seen:
                    seen.add(thread.id)
                    found.sources.append((label, thread))

    @staticmethod
    def _history_line(m: discord.Message, me_id: int, names: dict[int, str],
                      replies: list[tuple[hist.Line, int]]) -> hist.Line | None:
        """A message as a log line, or None for what isn't a message someone wrote (joins, pins, embeds only).
        Billy's own lines are marked so nobody else can pass for him (history.who)."""
        if m.type not in (discord.MessageType.default, discord.MessageType.reply):
            return None
        own = m.author.id == me_id
        bot = not own and (bool(getattr(m.author, "bot", False)) or getattr(m, "webhook_id", None) is not None)
        names[m.id] = hist.who(m.author.display_name, own=own, bot=bot)
        text = (getattr(m, "clean_content", None) or m.content or "").strip()
        files = [a.filename for a in m.attachments]
        if not text and not files:
            return None
        line = hist.Line(m.created_at.timestamp(), m.author.display_name, text, files=files, own=own, bot=bot)
        ref = m.reference
        if ref is not None and ref.message_id:
            resolved = ref.resolved
            if isinstance(resolved, discord.Message):
                line.reply_to = hist.who(resolved.author.display_name, own=resolved.author.id == me_id,
                                         bot=bool(getattr(resolved.author, "bot", False)) and resolved.author.id != me_id)
            else:
                replies.append((line, ref.message_id))
        return line

    # --- `billy search`: Discord's message search (router.SearchProvider)
    async def _search(self, message: discord.Message, query: srch.Query, ctx: Ctx) -> srch.Results | srch.Stats:
        """Discord's guild message search, as Billy, for the in: channels (they pass the permissions catch before
        anything is searched), else for every channel and thread that passes it, each with its threads
        (_search_channels), then the catch on every hit too (_SearchScope.may_show). Raises search.Problem with the
        reply when it can't search (or the player has to fix the query)."""
        started = time.monotonic()
        guild = message.guild
        if guild is None:
            raise srch.Problem(srch.DM_TEXT)
        me = guild.me
        if me is None:
            raise srch.Problem(srch.NO_ME)
        try:
            member = await self._asker(guild, message.author)
        except hist.HistoryError:
            raise srch.Problem(srch.NO_ASKER) from None
        scope = _SearchScope(self, guild, me, member, message.channel)
        if query.stats:
            stats = await self._search_stats(scope, started)
            log.info("Search stats for message %s; since the restart: %s", message.id, self.search_log.log_line())
            return stats
        authors = self._search_authors(guild, query)
        deadline = started + srch.SEARCH_TIMEOUT - srch.DEADLINE_MARGIN
        chosen = await self._search_in(scope, query, deadline)
        res = srch.Results(guild_id=guild.id, authors=authors, channels=[c.id for c in chosen])
        # Without in:, Discord would search every channel Billy can read: hits nobody here may see would take places
        # on the pages read, so whether a hit everyone may see shows (and what the footer says) would depend on them.
        # So the channels are named, the in: ones or all that pass the catch, each with its threads.
        asked, res.capped = await self._search_channels(scope, chosen or None, deadline)
        params = query.params(authors, asked, nsfw=scope.nsfw)
        me_id = self.user.id if self.user else me.id
        shown: list[dict] = []
        seen: set[int] = set()
        pages = 0
        # Hits the catch drops take no places: reading stops at the tenth hit shown, or once PAGES pages' worth of
        # hits everyone here may see were read, as if the dropped ones weren't there, so what is shown and skipped
        # never depends on them (Discord may count a private thread Billy was added to as its channel's). More
        # requests are made for that, at most MAX_PAGES.
        visible = 0
        done = False
        unasked = 0  # hits from a channel not asked for: a thread Discord counts as its channel's (for oet's log)
        for page in range(srch.MAX_PAGES if asked else 0):  # no channel everyone here may see: nothing to search
            offset = page * srch.PAGE
            begun = time.monotonic()
            try:
                pages += 1
                data = await self._search_page(
                    guild.id, [*params, ("limit", str(srch.PAGE)), ("offset", str(offset))], deadline)
            except Exception as e:  # noqa: BLE001 - after the first page, what was found so far still goes out
                if page == 0:
                    self.search_log.first_page(None)
                    raise
                if not isinstance(e, (srch.Problem, asyncio.TimeoutError)):
                    log.warning("Search page %d failed: %s", page + 1, type(e).__name__)
                res.stopped = srch.why_stopped(e)
                break
            if page == 0:  # the stats show only the first page: how many more are read depends on hidden hits
                self.search_log.first_page(time.monotonic() - begun)
                res.total = _count(data.get("total_results"))
            res.indexing = res.indexing or bool(data.get("doing_deep_historical_index"))
            threads = {int(t["id"]): t for t in data.get("threads") or []
                       if isinstance(t, dict) and str(t.get("id", "")).isdigit()}
            for group in data.get("messages") or []:
                msg = srch.pick(group)
                if msg is None or int(msg["id"]) in seen:
                    continue
                seen.add(int(msg["id"]))
                unasked += int(msg["channel_id"]) not in asked
                if not await scope.may_show(int(msg["channel_id"]), threads):
                    res.left_out += 1  # counted, never shown or logged
                    continue
                visible += 1
                if int(msg["id"]) == message.id or self._search_noise(msg, me_id):
                    res.skipped += 1  # the question itself, another search or Billy's answer to one
                else:
                    shown.append(msg)
                if len(shown) >= srch.MAX_HITS or visible >= srch.PAGES * srch.PAGE:
                    done = True
                    break
            if done or offset + srch.PAGE >= res.total:
                break
        res.names = await self._search_names(scope, shown)
        res.hits = [self._search_hit(guild, msg, me_id) for msg in shown]
        # for oet, to see how well Discord's search does (phase 1): numbers only, never a word of what was found
        log.info("Search for message %s: %d shown, %d left out, %d skipped, %d of %d results read in %.1f s (%d "
                 "pages), %d from a channel not asked for", message.id, len(shown), res.left_out, res.skipped,
                 len(seen), res.total, time.monotonic() - started, pages, unasked)
        return res

    async def _search_channels(self, scope: _SearchScope, chosen: list | None,
                               deadline: float) -> tuple[list[int], bool]:
        """What a search asks Discord for (channel_id), _named_channels' ids, and whether some were left out for
        Discord's limit (search.MAX_CHANNEL_IDS)."""
        ids = [c.id for c in await self._named_channels(scope, chosen, deadline)]
        return ids[:srch.MAX_CHANNEL_IDS], len(ids) > srch.MAX_CHANNEL_IDS

    async def _named_channels(self, scope: _SearchScope, chosen: list | None, deadline: float) -> list:
        """The channels and threads a search names: the in: channels (chosen, checked by _search_in) with their
        threads, or without in: (None) every channel and cached thread that passes the permissions catch with the
        threads of those. A channel's threads: the cached ones that pass the catch, and the archived public threads
        (and forum posts) of the text channels and forums (_archived_threads). Billy's cache holds only active
        threads. Searching a channel likely takes in its threads too (JDA's documentation, written against the live
        API, says so; not tried here): if it doesn't, a thread is searched only if it is named. The in: channels come
        first, then the channels, then the threads, each the most recently active first, so over Discord's limit
        (search.MAX_CHANNEL_IDS) threads are left out before any channel."""
        guild = scope.guild
        if chosen is None:
            first: list = []
            found = [c for c in _searchable_channels(guild) if await scope.may_show(c.id, {})]
        else:
            first, found = list(chosen), list(chosen)
            parents = {c.id for c in chosen}
            found += [t for t in guild.threads
                      if getattr(t, "parent_id", None) in parents and await scope.may_show(t.id, {})]
        listable = {c.id for c in [*guild.text_channels, *getattr(guild, "forums", [])]}
        found += await self._archived_threads(scope, [c for c in found if c.id in listable], deadline)
        found.sort(key=lambda c: (getattr(c, "type", None) in _THREADS, -(getattr(c, "last_message_id", None) or 0)))
        return list({c.id: c for c in [*first, *found]}.values())

    async def _archived_threads(self, scope: _SearchScope, parents: list, deadline: float) -> list:
        """The archived public threads (and forum posts) of these text channels and forums that pass the permissions
        catch (a public thread passes when its channel does), as _list_archived lists them. A channel whose list
        fails or comes late is still searched itself."""
        found: list = []
        for parent, thread in await self._list_archived(parents, deadline):
            about = {thread.id: {"id": str(thread.id), "type": getattr(thread.type, "value", thread.type),
                                 "parent_id": str(parent.id)}}
            if await scope.may_show(thread.id, about):  # the catch, as for every hit (a public thread passes when
                found.append(thread)                    # its channel does)
        return found

    @staticmethod
    async def _list_archived(parents: list, deadline: float) -> list[tuple]:
        """(channel, thread) for the archived public threads (and forum posts) of these text channels and forums:
        the newest search.ARCHIVED_THREADS of each, listed search.LIST_AT_ONCE channels at a time within
        search.LIST_TIMEOUT (and the deadline), in the channels' order. A channel whose list fails or comes late is
        named in the log."""
        gate = asyncio.Semaphore(srch.LIST_AT_ONCE)

        async def archived(parent) -> list:
            async with gate:
                threads = None
                try:  # the public ones: a text channel's default, and all a forum has (it takes no `private`)
                    threads = parent.archived_threads(limit=srch.ARCHIVED_THREADS)
                    return [(parent, t) async for t in threads]
                except Exception as e:  # noqa: BLE001 - named in the log: the channel itself is still searched
                    log.warning("Could not list archived threads in channel %s for a search: %s", parent.id,
                                type(e).__name__)
                    return []
                finally:
                    await _aclose(threads)

        tasks = [asyncio.ensure_future(archived(c)) for c in parents]
        if not tasks:
            return []
        done, pending = await asyncio.wait(tasks, timeout=max(0.0, min(srch.LIST_TIMEOUT, deadline - time.monotonic())))
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        if pending:
            log.warning("Archived threads of %d channel(s) not listed in time for a search", len(pending))
        return [pair for task in tasks if task in done for pair in task.result()]

    def _search_authors(self, guild: discord.Guild, query: srch.Query) -> list[int]:
        """The from: members as ids: mentions as they are, `from:me` is already the asker's, `from:billy` is Billy,
        and names are looked up among the members Billy has cached (no members intent: someone he hasn't seen
        lately is unknown by name, and the ask says how to pick them)."""
        ids: list[int] = []
        for who in query.authors:
            if who.kind == "id":
                ids.append(int(who.value))
            elif who.kind == "billy":
                ids.append(self.user.id if self.user else guild.me.id)
            else:
                ids.append(self._member_named(guild, str(who.value), who.said).id)
        return list(dict.fromkeys(ids))

    @staticmethod
    def _member_named(guild: discord.Guild, name: str, said: str):
        """A member by name: as written, else without the sentence's one full stop ("from:Kvis."; a member called
        "j.r." is still found as written first, and "from:Jr.." is "Jr.", never "Jr")."""
        for n in dict.fromkeys([name, srch.without_mark(name)]):
            member = guild.get_member_named(n)  # exact: a nickname, global name or username
            if member is not None:
                return member
            low = n.lower()  # else any case, if only one member fits
            found = {m.id: m for m in getattr(guild, "members", [])
                     if low in {str(getattr(m, key, None) or "").lower() for key in ("name", "display_name", "global_name")}}
            if len(found) == 1:
                return next(iter(found.values()))
            if found:
                raise srch.Problem(srch.many_members(srch.without_mark(said)), ask=True)
        raise srch.Problem(srch.unknown_member(srch.without_mark(said)), ask=True)

    async def _search_in(self, scope: _SearchScope, query: srch.Query, deadline: float) -> list:
        """The in: channels, checked like every hit BEFORE anything is searched. One the asker can't see (or a
        private thread) is "unknown", so its name is never confirmed; one that fails the rest is refused with a
        mention, which Discord shows by name only to those who can see it. A thread mentioned by id that Billy's
        cache doesn't hold (archived) is fetched; a name means a cached channel or thread, else (none called that,
        or none of those passes the checks) an archived thread or forum post (_archived_for_names, listed once per
        search)."""
        def usable(c) -> bool:
            return c is not None and getattr(c, "type", None) not in _NOT_SEARCHED and _viewable_by(c, scope.member)

        def called(candidates: list, names: list[str]) -> list:
            """The usable ones called the name as written, else without the sentence's one full stop ("in:#ops.")."""
            for name in names:
                found = [c for c in candidates if str(getattr(c, "name", "")).lower() == name and usable(c)]
                if found:
                    return found
            return []

        async def checked(visible: list) -> tuple[list, str]:
            """The ones that pass the checks, and the first refusal of the others."""
            ok: list = []
            refusal = ""
            for channel in visible:
                if not self._readable_by(channel, scope.me, scope.member):
                    refusal = refusal or srch.cant_read(channel.id)
                elif _nsfw(channel) and not scope.nsfw:
                    refusal = refusal or srch.age_restricted(channel.id)
                elif not await self._same_audience(scope.guild, scope.where, channel, scope.known):
                    # "ask me there" helps only if everyone who can see it can also read its older messages
                    here = getattr(_overwrite_channel(scope.where), "id", None)
                    if (here is not None and here == getattr(_overwrite_channel(channel), "id", None)
                            or not await self._same_audience(scope.guild, channel, channel, scope.known)):
                        refusal = refusal or srch.not_for_all(channel.id)
                    else:
                        refusal = refusal or srch.not_here(channel.id)
                else:
                    ok.append(channel)
            return ok, refusal

        archived: list | None = None  # listed once, for the first name that needs it
        chosen: list = []
        for where in query.channels:
            if where.kind == "id":
                channel = scope.guild.get_channel_or_thread(int(where.value))
                if channel is None:
                    channel = await self._uncached_thread(scope.guild, int(where.value))
                visible = [c for c in [channel] if usable(c)]
                ok, refusal = await checked(visible)
            else:
                names = list(dict.fromkeys([str(where.value), srch.without_mark(str(where.value))]))
                visible = called(_searchable_channels(scope.guild), names)
                ok, refusal = await checked(visible)
                if not ok:
                    # Billy's cache holds only active threads (an op thread is archived after a quiet day), and one
                    # called that everyone here may see beats a refusal for another one (the officers' own "raid")
                    if archived is None:
                        archived = await self._archived_for_names(scope, usable, deadline)
                    seen = {c.id for c in visible}
                    more = [c for c in called(archived, names) if c.id not in seen]
                    ok, also = await checked(more)
                    refusal, visible = refusal or also, visible + more
            if not visible:
                raise srch.Problem(srch.unknown_channel(srch.without_mark(where.said)), ask=True)
            if not ok:
                raise srch.Problem(refusal, ask=True)
            chosen += ok
        return list({c.id: c for c in chosen}.values())

    async def _archived_for_names(self, scope: _SearchScope, usable, deadline: float) -> list:
        """The archived public threads and forum posts an in: name can mean when no channel or active thread is
        called that: the newest search.ARCHIVED_THREADS of each text channel and forum the asker can see and Billy
        and the asker can read."""
        guild = scope.guild
        parents = [c for c in [*guild.text_channels, *getattr(guild, "forums", [])]
                   if usable(c) and self._readable_by(c, scope.me, scope.member)]
        return [thread for _, thread in await self._list_archived(parents, deadline)]

    @staticmethod
    async def _uncached_thread(guild: discord.Guild, channel_id: int):
        """A thread of this server that Billy's cache doesn't hold (discord.py keeps only active threads), fetched
        by its id; None when it isn't one Billy can see (or Discord fails: as unknown as a wrong id)."""
        try:
            channel = await asyncio.wait_for(guild.fetch_channel(channel_id), srch.REQUEST_TIMEOUT)
        except Exception:  # noqa: BLE001 - no such channel, another server's, no access, Discord trouble
            return None
        return channel if getattr(channel, "type", None) in _THREADS else None

    @staticmethod
    def _search_noise(msg: dict, me_id: int) -> bool:
        """Searches and Billy's answers to them repeat the words searched for: they'd crowd out what was said."""
        content = str(msg.get("content") or "")
        if str((msg.get("author") or {}).get("id")) == str(me_id):
            return srch.is_search_reply(content)
        return srch.is_search_message(content)

    async def _search_names(self, scope: _SearchScope, msgs: list[dict]) -> dict[str, str]:
        """How the mentions in the hits show: members by the name the server shows (else Discord's), roles by
        name, channels by name only when everyone here may see that channel (the same catch as a hit's)."""
        guild = scope.guild
        names: dict[str, str] = {}
        for msg in msgs:
            content = str(msg.get("content") or "")
            users = {str(u["id"]): u for u in msg.get("mentions") or []
                     if isinstance(u, dict) and str(u.get("id", "")).isdigit()}
            for uid in dict.fromkeys([*users, *re.findall(r"<@!?(\d{1,25})>", content)]):
                member = guild.get_member(int(uid))
                u = users.get(uid) or {}
                nick = u.get("member", {}).get("nick") if isinstance(u.get("member"), dict) else None
                name = member.display_name if member is not None else nick or u.get("global_name") or u.get("username")
                if name:
                    names[f"@{uid}"] = "@" + str(name)
            for rid in dict.fromkeys(re.findall(r"<@&(\d{1,25})>", content)):
                role = guild.get_role(int(rid))
                if role is not None:
                    names[f"&{rid}"] = "@" + str(role.name).lstrip("@")
            for cid in dict.fromkeys(re.findall(r"<#(\d{1,25})>", content)):
                channel = guild.get_channel_or_thread(int(cid))
                if channel is not None and await scope.may_show(int(cid), {}):
                    names[f"#{cid}"] = f"#{channel.name}"
        return names

    @staticmethod
    def _search_hit(guild: discord.Guild, msg: dict, me_id: int) -> srch.Hit:
        """A hit from Discord's JSON. The author by the name the server shows (else Discord's), marked when it's
        Billy or another bot (history.who, in search.py), so no hit can pass for Billy's answer."""
        author = msg.get("author") if isinstance(msg.get("author"), dict) else {}
        aid = int(author["id"]) if str(author.get("id", "")).isdigit() else 0
        member = guild.get_member(aid) if aid else None
        name = member.display_name if member is not None else author.get("global_name") or author.get("username")
        own = aid == me_id
        bot = not own and (bool(author.get("bot")) or msg.get("webhook_id") is not None)
        files = [str(f.get("filename") or "file") for f in msg.get("attachments") or [] if isinstance(f, dict)]
        return srch.Hit(int(msg["id"]), int(msg["channel_id"]), srch.snowflake_time(int(msg["id"])), str(name or "?"),
                        own=own, bot=bot, text=str(msg.get("content") or ""), files=files,
                        embeds=len(msg.get("embeds") or []))

    async def _search_stats(self, scope: _SearchScope, started: float) -> srch.Stats:
        """`billy search stats`: the text, voice and forum channels everyone here can see (that Billy and the asker
        can read), how many messages Discord finds in all of them and in the busiest ones (each with its threads, as
        a search names them), and what Billy saw of the search since he started (only what hidden hits can't
        change: SearchLog). Errors or the deadline leave what's missing out, and say so."""
        stats = srch.Stats()
        deadline = started + srch.STATS_TIMEOUT - srch.DEADLINE_MARGIN
        guild = scope.guild
        channels = [c for c in [*guild.text_channels, *guild.voice_channels, *getattr(guild, "forums", [])]
                    if await scope.may_show(c.id, {})]
        channels.sort(key=lambda c: getattr(c, "last_message_id", None) or 0, reverse=True)
        stats.channels = len(channels)
        if not channels:
            stats.state = "none"
            return self.search_log.fill(stats)
        named = await self._named_channels(scope, None, deadline)  # with their threads, as a search names them

        def with_threads(ids: list[int]) -> list[tuple[str, str]]:
            mine = list(dict.fromkeys([*ids, *(c.id for c in named if getattr(c, "parent_id", None) in ids)]))
            stats.capped = stats.capped or len(mine) > srch.MAX_CHANNEL_IDS
            return [("channel_id", str(c)) for c in mine[:srch.MAX_CHANNEL_IDS]]

        # over Discord's limit, the least recently active threads (then channels) are left out: the stats say so
        stats.capped = len(named) > srch.MAX_CHANNEL_IDS
        everywhere = [("channel_id", str(c.id)) for c in named[:srch.MAX_CHANNEL_IDS]]
        nsfw = [("include_nsfw", "true")] if scope.nsfw else []
        try:
            data = await self._search_page(
                guild.id, [*everywhere, ("sort_by", "timestamp"), ("sort_order", "asc"), ("limit", "1"), *nsfw],
                deadline)
            stats.total = _count(data.get("total_results"))
            stats.deep = bool(data.get("doing_deep_historical_index"))
            oldest = next(filter(None, map(srch.pick, data.get("messages") or [])), None)
            stats.oldest = srch.snowflake_time(int(oldest["id"])) if oldest else None
        except srch.StillIndexing as e:
            stats.state, stats.indexed = "indexing", e.documents
        except srch.Problem as e:
            stats.state, stats.problem = "failed", str(e)
        except asyncio.TimeoutError:
            stats.state, stats.problem = "failed", srch.TOO_SLOW
        except Exception as e:  # noqa: BLE001 - the numbers since the restart still go out
            log.warning("Search stats failed: %s", type(e).__name__)
            stats.state, stats.problem = "failed", srch.BROKEN
        if stats.state == "ok":
            busiest = channels[:srch.STATS_CHANNELS]
            for channel in busiest:
                try:
                    data = await self._search_page(guild.id, [*with_threads([channel.id]), ("sort_by", "timestamp"),
                                                              ("sort_order", "desc"), ("limit", "1"), *nsfw], deadline)
                except srch.Problem as e:
                    stats.why_not = stats.why_not or srch.why_stopped(e)
                    if isinstance(e, (srch.TooMuch, srch.StillIndexing)):
                        break  # asking again right now won't help
                    continue
                except Exception as e:  # noqa: BLE001 - a timeout (no time left) or Discord trouble: stop here
                    stats.why_not = stats.why_not or srch.why_stopped(e)
                    break
                newest = next(filter(None, map(srch.pick, data.get("messages") or [])), None)
                stats.counts.append(srch.ChannelCount(channel.id, _count(data.get("total_results")),
                                                      srch.snowflake_time(int(newest["id"])) if newest else None))
            stats.not_counted = len(busiest) - len(stats.counts)
        return self.search_log.fill(stats)

    async def _search_page(self, guild_id: int, params: list[tuple[str, str]], deadline: float) -> dict:
        """One search request, asked again (after Discord's retry_after, 1-5 s) while Discord says its index isn't
        ready (HTTP 202), at most INDEX_RETRIES more times. Raises search.StillIndexing then."""
        for attempt in range(srch.INDEX_RETRIES + 1):
            data = await self._search_request(guild_id, params, deadline)
            if not srch.not_indexed(data):
                return data
            self.search_log.not_indexed += 1
            wait = srch.index_wait(data)
            if attempt == srch.INDEX_RETRIES or time.monotonic() + wait >= deadline:
                break
            await asyncio.sleep(wait)  # outside the gate: other searches may go meanwhile
        raise srch.StillIndexing(data.get("documents_indexed") if isinstance(data, dict) else None)

    async def _search_request(self, guild_id: int, params: list[tuple[str, str]], deadline: float) -> dict:
        """One request to Discord's search: one at a time across Billy, within REQUEST_TIMEOUT and the deadline.
        discord.py waits out short rate limits itself (and logs them: _count_search_rate_limits counts those)."""
        route = discord.http.Route("GET", "/guilds/{guild_id}/messages/search", guild_id=guild_id)
        async with self._search_gate:
            left = deadline - time.monotonic()
            if left <= 0:
                raise asyncio.TimeoutError
            begun = time.monotonic()
            try:
                data = await asyncio.wait_for(self.http.request(route, params=params), min(srch.REQUEST_TIMEOUT, left))
            except discord.RateLimited as e:
                raise srch.TooMuch(e.retry_after) from None
            except discord.Forbidden as e:
                raise srch.Refused(e.status) from None
            except discord.HTTPException as e:
                if e.status == 400:
                    raise srch.Rejected(e.text) from None
                raise srch.Trouble(e.status) from None
            finally:
                self._search_bucket(route)
            self.search_log.record(time.monotonic() - begun)
        if not isinstance(data, dict):
            raise srch.Trouble(200)
        return data

    def _search_bucket(self, route) -> None:
        """Discord's search bucket (limit, left, reset) after a request: discord.py internals, so read with care
        and never depended on. Only once Discord named the bucket (before that discord.py's numbers are guesses).
        The stats show only its limit; what's left and when it resets go to the log (SearchLog)."""
        try:
            bucket = self.http._bucket_hashes.get(route.key)
            limit = self.http._buckets.get(f"{bucket}:{route.major_parameters}") if bucket else None
            if limit is not None:
                self.search_log.bucket = (int(limit.limit), int(limit.remaining), float(limit.reset_after))
        except Exception:  # noqa: BLE001 - only for `billy search stats`
            pass

    def _count_search_rate_limits(self) -> None:
        """discord.py waits out a 429 by itself and only logs it: a handler on its logger counts the ones for the
        search, for `billy search stats`. One handler per process (a Billy started again replaces the old one)."""
        try:
            logger = logging.getLogger("discord.http")
            for handler in list(logger.handlers):
                if isinstance(handler, srch.RateLimits):
                    logger.removeHandler(handler)
            logger.addHandler(self.search_log.rate_limits)
        except Exception:  # noqa: BLE001 - never stops Billy from starting
            log.exception("Could not count Discord's rate limits for the search")

    def _routing(self, message_id: int | None) -> None:
        """Note which message is being read. If reading it freezes Billy (the parser has had runaway regexes
        before), systemd restarts him and the catch-up would read it again, on every restart: the next run
        finds the note and skips that message instead."""
        try:
            if message_id is None:
                self.store.del_meta(ROUTING)
            else:
                self.store.set_meta(ROUTING, str(message_id))
        except Exception:  # noqa: BLE001 - never stops an answer
            log.exception("Could not note the message being read")

    def _stuck_message(self) -> int | None:
        try:
            stuck = int(self.store.get_meta(ROUTING) or 0) or None
        except Exception:  # noqa: BLE001
            log.exception("Could not read the message the last run was reading")
            return None
        if stuck:
            log.warning("The last run stopped while reading message %s: the catch-up skips it", stuck)
        return stuck

    def _late(self, asked_ts: float | None, did: str = "asked", away: bool = True) -> str:
        """'(You asked at 14:02:11 while I was restarting.)' under an answer that comes late. away=False: Billy was up
        then (his update of the answer failed, or a stop cut it off later): it is done only now."""
        if asked_ts is None or self.now() - asked_ts <= LATE_NOTE:
            return ""
        if not away:
            return f"\n-# (You {did} at {clock.server_clock(asked_ts)}. My update didn't go through then.)"
        return f"\n-# (You {did} at {clock.server_clock(asked_ts)} while I was restarting.)"

    def _save_answer(self, message: discord.Message, reply_ids: list[int], reminder_ids: list[int],
                     content: str | None = None, redo: bool = False) -> None:
        """content: the text the answer answers (the message's own unless said otherwise). redo: what Discord shows
        may not match this yet (an update on its way, failed or cut off): the next catch-up brings it up to date."""
        try:
            self.store.save_answer(message.id, message.channel.id, reply_ids, reminder_ids,
                                   message.content if content is None else content, redo)
        except Exception:
            log.exception("Could not save my answer to message %s", message.id)

    async def _send(self, message: discord.Message, text: str,
                    posted: Callable[[list[discord.Message]], None] | None = None) -> list[discord.Message]:
        """posted(sent): called as each part reaches Discord, before the next await (so a stop between parts
        leaves a row that knows the parts already posted)."""
        sent: list[discord.Message] = []
        for i, part in enumerate(chunks(text)):
            try:
                if i == 0:
                    msg = await message.reply(part, mention_author=False, allowed_mentions=NO_PINGS)
                else:
                    msg = await message.channel.send(part, allowed_mentions=NO_PINGS)
            except Exception:  # noqa: BLE001
                try:  # e.g. replying isn't allowed (threads without permission): plain message instead
                    msg = await message.channel.send(part, allowed_mentions=NO_PINGS)
                except Exception:
                    log.exception("Could not send reply to: %r", message.content)
                    break
            sent.append(msg)
            if posted is not None:
                posted(sent)
        return sent

    @staticmethod
    def _has_plan(message: discord.Message, reply: Reply) -> bool:
        """Does this answer get a send plan (on its first part), and with it Billy's ⏰?"""
        return bool(reply.plan) and message.guild is not None

    def _save_plan(self, message: discord.Message, reply: Reply, first_id: int) -> bool:
        """Saves the answer's send plan on its first part, without an await; True when it has one."""
        if not self._has_plan(message, reply):
            return False
        self.store.add_plan(message.guild.id, message.channel.id, first_id, message.author.id,  # type: ignore[union-attr]
                            reply.plan)
        return True

    async def _add_alarm(self, message: discord.Message, first_id: int) -> None:
        try:
            await message.channel.get_partial_message(first_id).add_reaction(ALARM)  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001
            log.warning("Could not add the ⏰ reaction")

    async def _attach_plan(self, message: discord.Message, reply: Reply, first_id: int) -> None:
        if self._save_plan(message, reply, first_id):
            await self._add_alarm(message, first_id)

    async def on_message(self, message: discord.Message) -> None:
        if getattr(message, "webhook_id", None) is not None:
            await self._watcher_message(message)
            return
        if message.author.bot:
            return
        # discord.py hands on_message the very object it caches, and an edit changes that object in place: the text
        # answered is read now, before any await (else a correction made meanwhile would pass for the text answered,
        # and its edit for a link preview)
        content = message.content
        m = TRIGGER.match(content)
        if not m:
            return
        async with self._lock(message.id):
            if self.store.get_answer(message.id) is not None:
                return  # already answered: the catch-up after a restart got to it first
            await self._answer(message, m.group(1), content=content)

    async def _answer(self, message: discord.Message, text: str, asked_ts: float | None = None, did: str = "asked",
                      content: str | None = None) -> None:
        # Commands and reminders are answered without an await, so the reminders they set are saved below
        # before anything else can run; only timing and chat messages wait for the AI (they set no reminders).
        # Noted as being answered until its ids are saved: a stop or crash while the answer is on its way leaves
        # the alive mark before it, so the catch-up answers it (its row has no ids yet). Each part is recorded as
        # soon as Discord has it, so whatever cuts this off later (a stop, a crash) leaves a row that knows the
        # answer: a later edit updates it instead of posting a second one. content: the text `text` comes from (see
        # on_message); the row records it, so an edit made while this answer was worked out is still applied. An
        # answer with a send plan stays marked to be redone from its first part until its plan is saved (after its
        # last part), so a stop between its parts leaves the next catch-up to finish it (the rest of it, its plan and
        # ⏰) instead of an answer whose ⏰ does nothing. So does one whose later part Discord failed: its plan is
        # saved, and the next catch-up posts the rows nobody was shown.
        asked = message.content if content is None else content
        with self._waiting_for_ai(message):
            reply = await self._reply(message, text, asked_ts)
            planned = self._has_plan(message, reply)

            def record(sent: list[discord.Message], redo: bool = True) -> None:
                self._save_answer(message, [s.id for s in sent], reply.reminder_ids, content=asked,
                                  redo=redo and planned and bool(sent))

            full = reply.text + self._late(asked_ts, did)
            record([])  # before the first send: an edit can find these reminders
            sent = await self._send(message, full, record)
            if sent and self._save_plan(message, reply, sent[0].id):
                # no await since the plan was saved: finished, unless a part failed (_send stops there)
                record(sent, redo=len(sent) < len(chunks(full)))
                await self._add_alarm(message, sent[0].id)

    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent) -> None:
        """A corrected question gets a corrected answer. Raw, so it also works for messages from before a
        restart (what Billy answered is in the database)."""
        after = getattr(payload, "message", None)
        if after is not None and getattr(after, "webhook_id", None) is not None:
            # the watcher's status, edited after each look
            note = self._watcher_seen(after, watcher.parse(after.content))
            if note:
                with contextlib.suppress(Exception):
                    await after.channel.send(note, allowed_mentions=NO_PINGS)
            return
        if after is None or after.author is None or after.author.bot:
            return
        if self._catchups:  # the catch-up may still hold an older copy of this message: it takes this one
            self._newer[after.id] = after
        async with self._lock(after.id):
            old = self.store.get_answer(after.id)
            if old is None:
                m = TRIGGER.match(after.content)
                cached = payload.cached_message
                changed = cached.content != after.content if cached is not None else after.edited_at is not None
                fresh = self.now() - after.created_at.timestamp() < EDIT_MAX_AGE
                if m and changed and fresh:  # edited INTO a "billy ..." message
                    await self._answer(after, m.group(1))
                return
            if old.content == after.content:
                return  # a link preview appeared, not an edit
            await self._update(after, old)

    def _plan_state(self, plan: Plan | None) -> list[tuple]:
        if plan is None:
            return []
        return sorted((r.author_id, tuple(r.targets), r.text, round(r.due_ts)) for r in self.store.plan_reminders(plan.id))

    async def _update(self, after: discord.Message, old: Answered, asked_ts: float | None = None,
                      use_ai: bool = True, redo: bool = False, away: bool = True) -> None:
        """asked_ts: when the message got its text, for an update done late (Billy was restarting, or his update
        failed then): a timing answer's clock is placed as it was then, reminders count from then, and the answer
        says when (away=False: Billy was up then). use_ai=False: the rules only (the catch-up: reminders that came
        due while Billy was away wait for its edits). redo: the answer on Discord answers this very text, but its
        row was never finished (the catch-up took Billy's reply as the answer to a question whose answer went out
        unrecorded): it is brought up to date, with its send plan and ⏰, without 'Updated for your edit'.

        Noted as being answered throughout, as _answer is: a stop meanwhile leaves the alive mark before the
        question. And the row matches what Discord shows at every await: until every part is through, it keeps the
        old text and is marked to be redone, so a stop, a crash or a failed part leaves something the next catch-up
        (or edit) finishes, however old the question."""
        with self._waiting_for_ai(after):
            await self._update_answer(after, old, asked_ts, use_ai, redo, away)

    async def _update_answer(self, after: discord.Message, old: Answered, asked_ts: float | None, use_ai: bool,
                             redo: bool, away: bool) -> None:
        m = TRIGGER.match(after.content)
        kind = self._kind(after, m.group(1)) if m else None
        # A command or a reminder does its work below, in the database (reminders set or cancelled, a setting
        # changed). Done again while Billy was up all along, it would do it twice (a second ping for a reminder that
        # went out meanwhile): when Discord misses its new answer (a failed part), its row takes the new text, and
        # the answer stays behind until the next edit. A stop in the middle still leaves it to be redone: what it set
        # can't have gone out meanwhile (reminders due while Billy is away wait for the catch-up, which redoes this
        # first). A timing answer, chat and a search are always done again.
        final = kind is not None and kind != "search"
        early: Reply | None = None
        if m and (kind == "search" or use_ai and self.ai.configured and kind is None):
            # A timing or chat message, or a search (no reminders of their own): the AI or Discord's search may
            # take a while, so it reads the new version FIRST. Everything below, in the database, then runs in one
            # go, without an await between. A search isn't AI: it runs again also without it (use_ai=False). The
            # row is marked first: a stop meanwhile leaves it to be redone, however old the question.
            self._save_answer(after, old.reply_ids, old.reminder_ids, content=old.content, redo=True)
            early = await self._reply(after, m.group(1), asked_ts)
        now = self.now()
        cancelled = self.store.cancel_ids(old.reminder_ids)  # reminders this message itself set
        cancelled += self.store.drop_subs(self.store.subs_from_message(after.id))  # it was a 'remind me 5 min before' reply
        plan_mid = old.reply_ids[0] if old.reply_ids else None
        old_plan = self.store.plan_by_message(plan_mid) if plan_mid else None
        subs = self.store.plan_subs(old_plan.id) if old_plan else []
        before = self._plan_state(old_plan)
        reply = early
        if reply is None and m and kind is None:  # timing or chat by the rules: they set nothing
            reply = self._route(after, m.group(1), asked_ts)
        # The sends still to come are the very same (a redo, or an edit that moved no send): the plan and its ⏰
        # reminders stay as they are (made again, a reminder that already went out would come again).
        same = (old_plan is not None and reply is not None and bool(reply.plan)
                and reply.plan == [r for r in old_plan.rows if r.send_ts > now])
        if old_plan is not None and not same:
            self.store.delete_plan(old_plan.message_id)
        if reply is None and m:
            # commands and reminders are read after the clean-up above, so a corrected reminder replaces the old one
            reply = self._route(after, m.group(1), asked_ts)
        reminder_ids = reply.reminder_ids if reply else []
        new_plan = old_plan if same else None
        if not same and reply is not None and reply.plan and after.guild is not None and plan_mid:
            self.store.add_plan(after.guild.id, after.channel.id, plan_mid, after.author.id, reply.plan)
            new_plan = self.store.plan_by_message(plan_mid)
            for sub in subs:  # everyone who asked for reminders keeps them, moved to the new send times
                make_plan_reminders(
                    self.store, new_plan, sub.user_id, sub.lead, now,  # type: ignore[arg-type]
                    mentions=sub.mentions, include_author=sub.include_author, source_message_id=sub.source_message_id,
                )
        changed = before != self._plan_state(new_plan)

        def record(ids: list[int]) -> None:
            """The row as Discord shows it now (see the docstring): the old text, to be redone."""
            self._save_answer(after, ids, reminder_ids, content=old.content, redo=True)

        record(list(old.reply_ids))  # before the first await: a redo (or the next edit) cancels the new reminders first

        if reply is None:
            text = "✏️ (Your message was edited and isn't for me any more.)"
        else:
            text = reply.text if redo else "✏️ **Updated for your edit.**\n" + reply.text
        if cancelled:
            text += f"\n-# {_plural(cancelled, 'reminder')} from before the edit cancelled."
        if subs:
            if new_plan is None:
                text += ("\n-# ⏰ The reminders on this answer are cancelled: no sends left." if before
                         else "\n-# ⏰ No sends left to remind about.")
            else:
                text += "\n-# ⏰ Everyone's reminders now follow the new times." if changed else "\n-# ⏰ Reminders unchanged."
        if not redo:  # (a redo answers the text the answer was for: nothing came late)
            text += self._late(asked_ts, "edited it", away)

        channel = after.channel
        parts = chunks(text)
        left = list(old.reply_ids)  # the old answer's parts not reached yet
        new_ids: list[int] = []
        failed = False  # a part didn't reach Discord: the row keeps the old text, so the update is done again
        for part in parts:
            if left:
                mid = left.pop(0)
                try:
                    await channel.get_partial_message(mid).edit(content=part, allowed_mentions=NO_PINGS)  # type: ignore[union-attr]
                except discord.NotFound:  # deleted: nothing left to edit
                    log.warning("My answer %s to message %s is gone, so it wasn't updated", mid, after.id)
                    record(new_ids + left)
                    continue
                except Exception:
                    log.exception("Could not update my answer after an edit")
                    failed = True
                # kept also when its edit failed: the send plan hangs on it, and the next edit must find both
                new_ids.append(mid)
            else:
                try:
                    new_ids.append((await channel.send(part, allowed_mentions=NO_PINGS)).id)
                except Exception:
                    log.exception("Could not update my answer after an edit")
                    failed = True
                    continue
                record(new_ids + left)  # posted: a redo edits it instead of posting it again
        while left:
            try:
                await channel.get_partial_message(left[0]).delete()  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001
                pass
            left.pop(0)
            record(new_ids + left)

        if reply is not None and plan_mid is None and new_ids:
            await self._attach_plan(after, reply, new_ids[0])
        elif plan_mid:
            # An answer a stop cut off (this redo, or an edit of a row still marked to be redone) may never have got
            # its ⏰: added whenever it has a plan (adding it again changes nothing).
            unfinished = redo or old.redo
            try:
                if old_plan is not None and new_plan is None and self.user is not None:
                    await channel.get_partial_message(plan_mid).remove_reaction(ALARM, self.user)  # type: ignore[union-attr]
                elif new_plan is not None and (old_plan is None or unfinished):
                    await channel.get_partial_message(plan_mid).add_reaction(ALARM)  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001
                log.warning("Could not update the ⏰ reaction after an edit")
            if unfinished and old_plan is None and new_plan is not None:
                # the answer had no plan while it was cut off: a ⏰ added to it meanwhile counts now (also when an
                # edit gets to it before the catch-up's redo, after the ⏰ sync)
                await self._sync_plan(new_plan)

        others = list(dict.fromkeys(s.user_id for s in subs if s.user_id != after.author.id))
        if others and plan_mid and changed:  # (their reminders all went out: nothing to tell them)
            who = " ".join(f"<@{u}>" for u in others)
            if new_plan is None:
                note = (f"✏️ {who}: <@{after.author.id}> edited the question and there's nothing left to remind about, "
                        f"so your ⏰ reminders for it are cancelled.")
            else:
                note = (f"✏️ {who}: <@{after.author.id}> edited the question, so I moved your ⏰ reminders to the new "
                        f"send times (`billy reminders` lists them).")
            await self._plan_note(after.channel.id, plan_mid, note, ping=others)
        # what Discord shows still answers the old text when a part failed: saved with that text, and marked, the
        # update is done again by the next catch-up (or edit, or Discord's update of the message when its link
        # previews come). Not a command's (see `final`).
        again = failed and not final
        self._save_answer(after, new_ids, reminder_ids, content=old.content if again else None, redo=again)

    # ------------------------------------------------------------------ ⏰ on a send plan
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        if str(payload.emoji) != ALARM or (self.user and payload.user_id == self.user.id):
            return
        if payload.member is not None and payload.member.bot:
            return
        if self.store.plan_by_message(payload.message_id) is None:
            return
        async with self._lock(payload.message_id):  # never at the same time as the ⏰ sync after a restart
            if not self._synced_already(payload.message_id, payload.user_id, "on"):
                await self._alarm_on(payload.message_id, payload.user_id)

    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent) -> None:
        if str(payload.emoji) != ALARM or (self.user and payload.user_id == self.user.id):
            return
        if self.store.plan_by_message(payload.message_id) is None:
            return
        async with self._lock(payload.message_id):
            if not self._synced_already(payload.message_id, payload.user_id, "off"):
                await self._alarm_off(payload.message_id, payload.user_id)

    def _synced_already(self, message_id: int, uid: int, change: str) -> bool:
        """A live ⏰ event for a change the sync after a restart has just made (the reaction came while it
        read the reactions): already handled, so it says nothing more. Each sync change covers one event."""
        found = self._synced.pop((message_id, uid), None)
        return found is not None and found[0] == change and self.now() - found[1] <= SYNC_ECHO

    async def _alarm_on(self, message_id: int, uid: int, away: bool = False) -> bool:
        """uid reacted ⏰ on a send plan: reminders 2 min before each of their sends, and a note.

        away: the reaction was added while Billy was restarting (found by the sync). Then someone who
        already has their own reminders on the plan (from ⏰ or a reply, even ones already delivered)
        was handled before, and nothing is said unless reminders were set. Returns whether anything was set."""
        # The plan is read here, with no wait before the changes below: an edit of the question may have
        # replaced it (new id, new send times) while the caller waited for Discord or for the lock.
        plan = self.store.plan_by_message(message_id)
        if plan is None:
            return False
        mine = self.store.get_sub(plan.id, uid, str(uid))
        if away and mine is not None:
            return False
        if mine is not None and self.store.plan_reminders(plan.id, uid):
            text = (f"<@{uid}>: you already have reminders for this, {_span(mine.lead)} before each send. "
                    f"Remove ⏰ to cancel them.")
            ids: list[int] = []
        else:
            ids, text = make_plan_reminders(self.store, plan, uid, DEFAULT_LEAD, self.now())
            if away and not ids:
                return False  # their sends have passed: nothing changed, so nothing to say
            text = f"<@{uid}>: {text}" + ("\n-# (You reacted ⏰ while I was restarting.)" if away else "")
        await self._plan_note(plan.channel_id, plan.message_id, text)
        return bool(ids)

    async def _alarm_off(self, message_id: int, uid: int, away: bool = False) -> bool:
        """uid removed their ⏰: their own reminders on the plan are cancelled. Reminders they asked for
        teammates by reply ('remind @Bo 5 min before') stay.

        away: the reaction was found gone after a restart. A missing reaction says nothing about
        reminders asked for by reply ('billy remind me 5 min before'), so only the ones ⏰ made go.
        Returns whether any were cancelled."""
        plan = self.store.plan_by_message(message_id)  # read now, like in _alarm_on
        if plan is None:
            return False
        subs = self.store.plan_subs(plan.id, uid)
        # source_message_id is None only for subscriptions made by ⏰ (a reply records itself)
        drop = [s for s in subs if s.include_author and (not away or s.source_message_id is None)]
        n = self.store.drop_subs(drop)
        if not n:
            return False
        kept = [rid for s in subs if s not in drop for rid in s.reminder_ids
                if (r := self.store.get(plan.guild_id, rid)) is not None and r.done == 0]
        ids = ", ".join(f"#{i}" for i in kept)
        if away:
            text = f"🗑️ <@{uid}>: {_plural(n, 'reminder')} for this answer cancelled (⏰ removed while I was restarting)."
            if kept:
                text += f" The {_plural(len(kept), 'reminder')} you asked for by reply ({ids}) stay: `billy cancel N` removes one."
        else:
            text = f"🗑️ <@{uid}>: {_plural(n, 'reminder')} for this answer cancelled (⏰ removed)."
            if kept:
                text += f" The {_plural(len(kept), 'reminder')} you asked for teammates ({ids}) stay: `billy cancel N` removes one."
        await self._plan_note(plan.channel_id, plan.message_id, text)
        return True

    async def _plan_note(self, channel_id: int, message_id: int, text: str, ping: list[int] | None = None) -> None:
        try:
            channel = self.get_channel(channel_id) or await self.fetch_channel(channel_id)
            ref = discord.MessageReference(message_id=message_id, channel_id=channel_id, fail_if_not_exists=False)
            allowed = _pings(ping) if ping else NO_PINGS
            for i, part in enumerate(chunks(text)):
                await channel.send(part, reference=ref if i == 0 else None, allowed_mentions=allowed)  # type: ignore[union-attr]
        except Exception:
            log.exception("Could not post the reminder confirmation")

    # ------------------------------------------------------------------ catching up after a restart
    def _mark_alive(self) -> None:
        if self._stopping:  # see _stop: the last mark stays
            return
        try:
            # never past a message still waiting for the AI: a restart now would leave it unanswered
            oldest = min((posted for posted, _ in self._answering.values()), default=math.inf)
            self.store.set_meta(LAST_ALIVE, f"{min(self._heard(), oldest - 1):.3f}")
        except Exception:  # noqa: BLE001
            log.exception("Could not store the alive mark")

    def _heard(self) -> float:
        """When Billy last heard from Discord's gateway (at least every heartbeat, about 41 s). After a silent
        network loss, discord.py notices only when nothing has come for a minute, and Billy counts as
        connected until then: the alive mark must not claim that minute, or a catch-up after a failed
        resume would start after the messages he missed."""
        now = self.now()
        try:  # discord.py's own record (not public API): without it, the clock alone
            ago = time.perf_counter() - self.ws._keep_alive._last_recv  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001
            return now
        return now - max(0.0, ago)

    async def _alive_loop(self) -> None:
        """While connected, note the time every few seconds: after a restart, Billy reads what he
        missed since then. Not while a catch-up runs, so a crash in the middle of one can't lose it."""
        while not self.is_closed():
            if self.connected and not self._catchups:
                self._mark_alive()
            await asyncio.sleep(ALIVE_EVERY)

    def _away_from(self) -> float:
        """From when Billy may have missed something: a little before he was last connected (the alive mark). With
        no mark yet (the first start of this version): just before this process started."""
        try:
            last = float(self.store.get_meta(LAST_ALIVE) or "nan")
        except Exception:  # noqa: BLE001 - a bad mark must never stop Billy from starting
            log.exception("Could not read the alive mark")
            last = math.nan
        return last - CATCHUP_MARGIN if math.isfinite(last) else self.started - CATCHUP_FIRST

    def _catch_up_start(self, end: float, away: float | None = None) -> float:
        """Where a catch-up starts reading: from `away` (_away_from()), never more than CATCHUP_MAX back."""
        return max(self._away_from() if away is None else away, end - CATCHUP_MAX)

    async def _catch_up(self, start: float, end: float, away: float | None = None) -> None:
        """Answer what was asked between `start` and `end` (while Billy was away), apply edits made
        meanwhile (also to older questions that still matter), then sync the ⏰ reactions on send plans.
        Everything is checked against what Billy already answered (in the database, or a reply of his in
        the channel), so nothing is answered twice. away: from when Billy may have missed something (_away_from();
        `start` unless said otherwise): an edit made before it was made while he was up."""
        try:
            async with self._catchup_lock:
                self._away = start if away is None else away
                answered = updated = read = 0
                channels: set[int] = set()
                # First everything the reminders held for the catch-up depend on: edits (with the rules only,
                # no waiting for the AI) and the ⏰ sync. New questions and edited chat questions (they change no
                # reminders) come after, when the held reminders may go: their AI step can take a while.
                new: list[tuple[discord.Message, dict[int, int | None]]] = []
                for channel in self._history_channels(start):
                    read += 1
                    try:
                        u = await self._catch_up_channel(channel, start, end, new)
                    except Exception as e:  # noqa: BLE001 - Forbidden, NotFound, HTTP errors: skip that channel
                        log.warning("Catch-up skipped channel %s: %s", channel.id, e)
                        continue
                    updated += u
                    if u:
                        channels.add(channel.id)
                older = await self._catch_up_older_edits(start, new)
                updated += len(older)
                channels.update(older.values())
                alarms = await self._sync_alarms()
                if self._catchups == 1:  # (another reconnect's catch-up still to come: it holds them)
                    self.hold_before = None
                for m, replied in new:
                    try:
                        done = await self._catch_up_message(m, replied)
                    except Exception:  # noqa: BLE001 - one message never stops the rest
                        log.exception("Catch-up failed on message %s", m.id)
                        continue
                    answered += done == "answered"
                    updated += done == "updated"
                    if done in ("answered", "updated"):
                        channels.add(m.channel.id)
                log.info("Catch-up from %s: answered %d and updated %d message(s) from %d channel(s) (%d read), "
                         "%d ⏰ change(s)", clock.server_clock(start), answered, updated, len(channels), read, alarms)
                self.last_catchup = (answered, updated, alarms)
        except Exception:  # noqa: BLE001
            log.exception("Catch-up failed")
        finally:
            self._catchups -= 1
            if not self._catchups:
                self._newer.clear()
                self.hold_before = None
                if self.connected:
                    self._mark_alive()

    def _history_channels(self, since: float) -> list:
        """Text channels, text-in-voice channels and active threads that Billy may read the history of
        and that have had a message since `since` (the others need no call to Discord)."""
        found = []
        for guild in self.guilds:
            me = guild.me
            if me is None:
                continue
            for channel in [*guild.text_channels, *guild.voice_channels, *guild.threads]:
                last = getattr(channel, "last_message_id", None)
                if not last or discord.utils.snowflake_time(last).timestamp() < since:
                    continue
                try:
                    perms = channel.permissions_for(me)
                except Exception:  # noqa: BLE001
                    continue
                if perms.view_channel and perms.read_message_history:
                    found.append(channel)
        return found

    async def _catch_up_channel(self, channel, start: float, end: float,
                                new: list[tuple[discord.Message, dict[int, int | None]]]) -> int:
        """Applies the edits to one channel's messages between `start` and `end` (how many), and adds the new
        questions among them to `new`, to be answered later."""
        history = channel.history(
            limit=CATCHUP_LIMIT, after=discord.Object(_snowflake(start) - 1),
            before=discord.Object(_snowflake(end, high=True) + 1), oldest_first=True,
        )
        messages = [m async for m in history]
        me = self.user.id if self.user else None
        replied: dict[int, int | None] = {}  # a question -> Billy's (first) reply to it
        for m in messages:
            if m.author.id == me and m.reference is not None and m.reference.message_id:
                replied.setdefault(m.reference.message_id, m.id)
        updated = 0
        for m in messages:
            if m.author.bot:
                continue
            try:
                done = await self._catch_up_message(m, replied, answer=False)
            except Exception:  # noqa: BLE001 - one message never stops the rest
                log.exception("Catch-up failed on message %s", m.id)
                continue
            if done == "new":
                new.append((m, replied))
            updated += done == "updated"
        return updated

    async def _catch_up_message(self, m: discord.Message, replied: dict[int, int | None],
                                answer: bool = True) -> str | None:
        """'answered', 'updated' (edited while Billy was away) or None (nothing to do). replied: the messages a
        reply of Billy's in the channel points to, and that reply (None: not known). answer=False: a question to
        answer (or an edited chat question, or an answer to bring up to date with the AI) is left as it is and
        'new' returned (it's done after the ⏰ sync, with the AI)."""
        async with self._lock(m.id):  # the same lock as live messages and edits: never answered twice
            m = self._newest(m)  # edited live since it was read from Discord: the live copy wins
            old = self.store.get_answer(m.id)
            if m.id == self._stuck:
                await self._skip_stuck(m, old)
                return None
            if old is not None and not old.reply_ids and replied.get(m.id):
                # Billy's answer went out, but he stopped before Discord's reply told him its id (so neither it nor
                # its send plan was recorded): his reply in the channel is the answer. A timing answer is brought up
                # to date below (its send plan and ⏰); the others stand as they are.
                old = Answered(old.message_id, old.channel_id, [replied[m.id]], old.reminder_ids,  # type: ignore[list-item]
                               old.content, redo=self._timing(m))
                self._save_answer(m, old.reply_ids, old.reminder_ids, content=old.content, redo=old.redo)
            if old is not None and old.content != m.content:
                chat = self._chat_edit(m, old)
                if (chat or self._search_edit(m, old)) and not answer:
                    # no reminders hang on it: the AI (or Discord's search) may read it after the held reminders went
                    return "new"
                edited = m.edited_at.timestamp() if m.edited_at else None
                # edited while Billy was up: his update failed then (or a stop cut it off), it isn't late for a restart
                await self._update(m, old, edited, use_ai=chat, away=edited is None or edited >= self._away)
                return "updated"
            if old is not None and old.redo:
                if not self._timing(m):  # (edited back to the text the row has: a command, chat or a search stands)
                    self._save_answer(m, old.reply_ids, old.reminder_ids, content=old.content)
                    return None
                if not answer:
                    return "new"  # read again with the AI, after the held reminders went: nothing waits for it
                # placed as when it got this text: a redo hours later is about the landing she asked about then
                await self._update(m, old, _stamp(m), use_ai=True, redo=True)
                return "updated"
            if old is not None and (old.reply_ids or m.id in replied):
                return None  # answered before Billy went away
            match = TRIGGER.match(m.content)
            if not match or m.id in replied:
                return None  # not for Billy, or his reply to it is right there
            if old is not None:
                # Saved, but the answer never went out (Billy was stopped in the middle, or every send
                # failed): answered now, without the reminders the first try set (cancelled at once: they
                # may be among the reminders held for the catch-up).
                self.store.cancel_ids(old.reminder_ids)
            if not answer:
                return "new"
            # an edited message counts from its edit, as a live edit does ("remind me in 20 min")
            await self._answer(m, match.group(1), _stamp(m), "edited it" if m.edited_at else "asked")
            return "answered"

    def _chat_edit(self, m: discord.Message, old: Answered) -> bool:
        """An edited chat question that stays one: no reminders or send plan of its own before the edit, and no
        command or time after it. Nothing the catch-up holds back depends on it, so it's updated with the AI (as
        a live edit is), after the held reminders went, not with the rules only (the small talk: it would replace
        e.g. an answer from the chat history)."""
        match = TRIGGER.match(m.content)
        if not match or not self.ai.configured or old.reminder_ids:
            return False
        if old.reply_ids and self.store.plan_by_message(old.reply_ids[0]) is not None:
            return False
        self._routing(m.id)  # regex work on a player's text: inside the freeze guard
        try:
            return is_chat(match.group(1))
        except Exception:  # noqa: BLE001
            log.exception("Failed on message: %r", m.content)
            return False
        finally:
            self._routing(None)

    def _search_edit(self, m: discord.Message, old: Answered) -> bool:
        """An edited question that is a `billy search` now, with no reminders or send plan of its own before the
        edit. Nothing the catch-up holds back depends on it, so it's searched again after the held reminders
        went (Discord's search can take a while). Only its first word is looked at: no freeze guard needed."""
        match = TRIGGER.match(m.content)
        if not match or old.reminder_ids:
            return False
        if old.reply_ids and self.store.plan_by_message(old.reply_ids[0]) is not None:
            return False
        return is_search(match.group(1))

    def _timing(self, m: discord.Message) -> bool:
        """A timing question (not a command, chat or a search): the only answers with a send plan, and the only ones
        whose answer is worked out again without side effects (no reminders, no AI chat, no search)."""
        match = TRIGGER.match(m.content)
        if not match or is_search(match.group(1)):
            return False
        self._routing(m.id)  # regex work on a player's text: inside the freeze guard
        try:
            return command_kind(match.group(1)) is None and not is_chat(match.group(1))
        except Exception:  # noqa: BLE001
            log.exception("Failed on message: %r", m.content)
            return False
        finally:
            self._routing(None)

    def _newest(self, m: discord.Message) -> discord.Message:
        live = self._newer.get(m.id)
        return live if live is not None and _stamp(live) >= _stamp(m) else m

    async def _skip_stuck(self, m: discord.Message, old: Answered | None) -> None:
        """The last run froze while reading this message (systemd restarted it). Reading it again would
        freeze Billy on every restart, so it gets a short note instead, once."""
        self._stuck = None
        log.warning("Catch-up skips message %s: the last run froze on it", m.id)
        sent = await self._send(m, STUCK_NOTE)
        if old is None:
            self._save_answer(m, [s.id for s in sent], [])
        else:  # the earlier answer stays (a new edit updates it as usual)
            self._save_answer(m, old.reply_ids, old.reminder_ids)

    async def _catch_up_older_edits(self, start: float, new: list[tuple[discord.Message, dict[int, int | None]]]
                                    ) -> dict[int, int]:
        """Questions asked before the window that still matter (a send or a reminder still to come) and
        were edited while Billy was away, or whose answer is to be brought up to date (an update that failed or was
        cut off): their answers are updated, as after a live edit, with the rules only. The ones that wait for the
        AI or Discord's search (chat, a search, a timing answer read again) are added to `new`, done after the ⏰
        sync, as the window's are. The window's history doesn't have them. Returns {message id: channel id} of the
        ones updated."""
        now = self.now()
        older = [a for a in self.store.open_answers(now)
                 if now - EDIT_MAX_AGE < discord.utils.snowflake_time(a.message_id).timestamp() < start]
        updated: dict[int, int] = {}
        for a in sorted(older, key=lambda a: a.message_id, reverse=True)[:CATCHUP_OLDER]:
            try:
                channel = self.get_channel(a.channel_id) or await self.fetch_channel(a.channel_id)
                m = await channel.fetch_message(a.message_id)  # type: ignore[union-attr]
                if not a.redo and (m.edited_at is None or m.content == a.content):
                    continue
                # answered long before (that reply isn't in the window): only the edit (or the redo) matters here
                done = await self._catch_up_message(m, {m.id: None}, answer=False)
                if done == "new":
                    new.append((m, {m.id: None}))
                elif done == "updated":
                    updated[m.id] = a.channel_id
            except Exception as e:  # noqa: BLE001 - deleted, no access, Discord trouble: leave it
                log.warning("Catch-up couldn't check message %s for edits: %s", a.message_id, e)
        return updated

    async def _sync_alarms(self) -> int:
        """⏰ added or removed while Billy was away, on plans that still have sends to come: handled as
        if he had seen it happen. Returns how many people's reminders changed."""
        self._synced = {k: v for k, v in self._synced.items() if self.now() - v[1] <= SYNC_ECHO}
        changes = 0
        for plan in self.store.live_plans(self.now()):
            changes += await self._sync_plan(plan)
        return changes

    async def _sync_plan(self, plan: Plan) -> int:
        """The ⏰ sync for one plan: how many people's reminders changed."""
        changes = 0
        mid = plan.message_id
        try:
            async with self._lock(mid):
                reacted = await self._alarm_users(plan)
                for uid in sorted(reacted):
                    if await self._alarm_on(mid, uid, away=True):
                        changes += 1
                        self._synced[(mid, uid)] = ("on", self.now())
                # who has ⏰-made reminders: read after the waits above (an edit may have replaced the plan)
                now_plan = self.store.plan_by_message(mid)
                subs = self.store.plan_subs(now_plan.id) if now_plan else []
                for uid in dict.fromkeys(s.user_id for s in subs if s.source_message_id is None):
                    if uid not in reacted and await self._alarm_off(mid, uid, away=True):
                        changes += 1
                        self._synced[(mid, uid)] = ("off", self.now())
        except Exception as e:  # noqa: BLE001 - the message or its reactions can't be read: leave that plan alone
            log.warning("⏰ sync skipped the plan on message %s: %s", mid, e)
        return changes

    async def _alarm_users(self, plan: Plan) -> set[int]:
        """Who has a ⏰ on the plan's message now (people only: no bots, not Billy). Raises if that
        can't be read in full, so a half-read list never cancels anyone's reminders."""
        channel = self.get_channel(plan.channel_id) or await self.fetch_channel(plan.channel_id)
        message = await channel.fetch_message(plan.message_id)  # type: ignore[union-attr]
        users: set[int] = set()
        for reaction in message.reactions:
            if str(reaction.emoji) != ALARM:
                continue
            # Discord lists super (burst) reactions only when asked for them; the live events count both
            kinds = [discord.ReactionType.normal] + ([discord.ReactionType.burst] if reaction.burst_count else [])
            for kind in kinds:
                async for user in reaction.users(type=kind):
                    if not user.bot and not (self.user and user.id == self.user.id):
                        users.add(user.id)
        return users

    # ------------------------------------------------------------------ update messages
    # --- the attack watcher (billy/watcher.py): its reports, and warning when it goes quiet ---

    def _watcher_seen(self, message: discord.Message, report: watcher.Report | None) -> str | None:
        """Notes a sign of life from a watcher; returns a "back again" note to post, if any."""
        if report is None:
            return None
        try:
            seen = watcher.load(self.store.get_meta(watcher.META_KEY))
            note = watcher.heard(seen, report, message.channel.id, _stamp(message))  # an edit: when it was edited
            self.store.set_meta(watcher.META_KEY, watcher.dump(seen))
            return note
        except Exception:  # noqa: BLE001
            log.exception("Could not note the watcher's sign of life")
            return None

    async def _watcher_message(self, message: discord.Message) -> None:
        """A webhook message: the watcher's report of new attacks (answered with the landings) or its status."""
        report = watcher.parse(message.content)
        if report is None:
            return  # some other webhook (or a garbled report): not Billy's business
        note = self._watcher_seen(message, report)
        if note:
            with contextlib.suppress(Exception):
                await message.channel.send(note, allowed_mentions=NO_PINGS)
        if report.kind != "atk":
            return
        try:
            try:
                ts_seen = json.loads(self.store.get_meta(watcher.TS_KEY) or "{}")
            except ValueError:
                ts_seen = {}
            text = watcher.alert(report, message.created_at.timestamp(), ts_seen)
            with contextlib.suppress(Exception):
                self.store.set_meta(watcher.TS_KEY, json.dumps(ts_seen))
        except Exception:  # noqa: BLE001
            log.exception("Could not read the watcher's report %s", message.id)
            return
        log.info("Watcher report %s: %d attacks on %s", message.id, len(report.attacks), report.village)
        await self._send(message, text)

    async def _watcher_loop(self) -> None:
        await self.wait_until_ready()
        while not self.is_closed():
            try:
                seen = watcher.load(self.store.get_meta(watcher.META_KEY))
                quiet = watcher.overdue(seen, self.now(), self.started)
                if quiet:
                    self.store.set_meta(watcher.META_KEY, watcher.dump(seen))
                for channel_id, text in quiet:
                    try:
                        channel = self.get_channel(channel_id) or await self.fetch_channel(channel_id)
                        await asyncio.wait_for(channel.send(text, allowed_mentions=NO_PINGS), SEND_TIMEOUT)  # type: ignore[union-attr]
                    except Exception:  # noqa: BLE001
                        log.exception("Could not say that the watcher went quiet in %s", channel_id)
            except Exception:  # noqa: BLE001
                log.exception("Could not check on the watcher")
            await asyncio.sleep(60)

    async def _updates_loop(self) -> None:
        await self.wait_until_ready()
        while not self.is_closed():
            try:
                await self._announce_deploy()
            except Exception:  # noqa: BLE001
                log.exception("Could not check for a deploy to announce")
            await asyncio.sleep(UPDATES_EVERY)

    async def _announce_deploy(self) -> None:
        """Post the newest deploy from the auto-deploy state file in the update channel, once. Old
        ones (after a long downtime), ones with nothing to say, and any while no channel is chosen are
        only marked as seen."""
        try:
            state = autodeploy.read_state(self.autodeploy_state)
        except autodeploy.StateError as e:
            log.warning("Can't read the auto-deploy state file: %s", e)
            return
        ld = autodeploy.last_deploy(state) if state else None
        if ld is None or self.store.get_meta(autodeploy.ANNOUNCED) == str(ld["id"]):
            return
        try:
            text = autodeploy.announcement(ld)
        except Exception:  # noqa: BLE001 - a garbled entry is skipped, not retried every 30 s forever
            log.exception("Can't make an update message from deploy %s; skipping it", ld["id"])
            text = None
        ts = ld.get("ts")
        fresh = type(ts) in (int, float) and self.now() - ts <= autodeploy.MAX_AGE
        where = self.store.get_meta(autodeploy.UPDATES_CHANNEL)
        if text and fresh and where:
            sending, sent = False, 0
            try:
                channel = self.get_channel(int(where)) or await self.fetch_channel(int(where))
                for part in chunks(text):
                    sending = True
                    await asyncio.wait_for(channel.send(part, allowed_mentions=NO_PINGS), SEND_TIMEOUT)  # type: ignore[union-attr]
                    sent += 1
                log.info("Announced deploy %s in %s", ld["id"], where)
            except (discord.Forbidden, discord.NotFound) as e:
                log.warning("Can't post the update message in %s (%s); skipping it", where, e)
            except Exception as e:  # noqa: BLE001
                # A send that timed out may well have been posted (Discord only answered slowly), and so
                # has the first part of a message that failed later: once at most, never twice.
                if not sent and not (sending and isinstance(e, asyncio.TimeoutError)):
                    log.warning("Could not post the update message yet (trying again soon): %s", e)
                    return
                log.warning("Posting the update message in %s may not have worked (%s); not trying again",
                            where, type(e).__name__)
        self.store.set_meta(autodeploy.ANNOUNCED, str(ld["id"]))
