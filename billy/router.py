"""What Billy answers to a "billy ..." message. No Discord here, so all of it can be tested.

bot.py strips the trigger word, builds a Ctx (who, where, now, the database) and sends the Reply.

Two steps: prepare() is everything rule-based (commands and reminders are final there, and timing messages get
the rules' answer), finish() is the optional AI part (a second reading of timing messages, chat answers, answers
from the chat history). route() = prepare() + finish() without AI: what Billy answers with his rules alone.

A message may start with an AI model's name (`billy opus plan the op`, take_model): that word picks the model for
that message and is removed before anything else reads the message.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from dataclasses import dataclass, field, replace
from typing import Any, Awaitable, Callable, ContextManager

from billy import ai as aimod
from billy import autodeploy, clock
from billy import history as hist
from billy import reminders as rem
from billy import search as srch
from billy.reply import compose
from billy.smalltalk import chat
from billy.store import Plan, PlanRow, PlanSub, Store
from billy.timecalc import CalcError
from billy.understand import NotUnderstood, Request, Token, has_time, time_tokens, understand

log = logging.getLogger("billy")

MAX_INPUT = 1800  # characters: longer messages are refused, not parsed
DEFAULT_LEAD = 120  # seconds: a ⏰ on a send plan reminds this long before each send

HELP_TEXT = (
    "**Billy** 🤖 your timing bot. Start with `billy` and write it the way you'd say it.\n"
    "\n"
    "**⏱️ Send times** (Travian server time, always with seconds)\n"
    "• `billy def must land 19:04:59, travel time 3:06:08`\n"
    "• `billy 19:04:59 3:06:08` works too (landing, then travel). Travel can also be `2h 10m 5s`\n"
    "\n"
    "**📋 Send list**: one landing time, several villages or players\n"
    "• `billy land 23:50:01 Suedi 0:31:37, NotPooh 0:23:05, @Kvis 0:20:00`\n"
    "• Rows in the same second keep your order: send them top to bottom.\n"
    "\n"
    "**🛬 Landing time**: already sent? `billy sent at 15:58:51, travel 3:06:08`\n"
    "**🏛️ Build start**: `billy palace must finish 20:20:00, build time 0:13:50`\n"
    "**🏠 Follow-home**: `billy follow home: he hits 16:41:06, return 9:05, my travel 7:29`\n"
    "\n"
    "**⏰ Reminders**\n"
    "• React ⏰ on a send time or list: I remind you 2 min before each send (@mention rows: that player).\n"
    "  Or reply to it: `billy remind me 5 min before`\n"
    "• `billy remind me 2 min before 23:58:51 to send def from A12`\n"
    "• `billy remind me in 20 minutes to send an attack` (also `1h 30m`, `tomorrow 08:00`)\n"
    "• `billy remind @Kvis @Pelle in 10 min to send chiefs` (add `me` to get it too)\n"
    "• `billy reminders` lists them, `billy cancel 3` removes one\n"
    "• `billy time` = server time (https://time.is/London), `billy status` = am I healthy\n"
    "• `billy updates here` / `off`: update news in this channel\n"
    "\n"
    "**🔎 Search**: `billy search WW push from:@Erik in:#ops during:2026-03` (`billy search` = how)\n"
    "\n"
    "**Tips**\n"
    "• Travel looks like `3:06:08`. With two-digit hours (`03:06:08`), put `travel` in front.\n"
    "• The bullets under each answer show what I understood.\n"
    "• Unsure what a time means (or AI disagrees)? I ask instead of guessing. Edit your message and I'll update.\n"
    "\n"
    "**💬 AI**: `billy how do I scout safely?`, `billy what did we decide yesterday?` (I read the channels you "
    "can see). Start with `haiku`, `sonnet`, `opus` or `think hard` to pick a model. `billy ai` = on/off, models, "
    "cost (`billy ai off`, `billy ai on`, `billy ai model opus`). Also `billy ping`."
)


@dataclass
class Ctx:
    now: float
    author_id: int
    author_name: str = "you"
    guild_id: int | None = None
    channel_id: int = 0
    message_id: int | None = None
    store: Store | None = None
    latency_ms: int | None = None
    status: Callable[[], str] | None = None
    reply_plan: Plan | None = None  # the message is a reply to one of Billy's send plans
    # when the message was posted (or edited), if Billy answers it late (he was restarting, or his update of the
    # answer failed): "remind me in 20 min" counts from then, and a timing answer's clock is placed as it was then
    # (the landing she asked about). Countdowns, "that was 2 min ago" and the ⏰ plan stay about `now`.
    asked_ts: float | None = None
    ai: Any = None  # the AI (billy.ai.AI), for `billy ai`. The commands never call the API
    # The bot's clock: finish() works a timing answer out again at the moment it's posted, after the AI took
    # its time (the countdown and the ⏰ plan are about then). None (route(), tests): `now` throughout.
    clock: Callable[[], float] | None = None
    # The bot's freeze guard, around the rule work finish() does after the AI (never around an API call)
    guard: Callable[[], ContextManager[Any]] | None = None


@dataclass
class Reply:
    text: str
    route: str
    kind: str = "answer"  # "answer" | "asks"
    plan: list[PlanRow] = field(default_factory=list)  # attach ⏰ and store as a send plan
    reminder_ids: list[int] = field(default_factory=list)  # reminders this message created


def _who(ids: list[int], author_id: int) -> str:
    names = ["you" if i == author_id else f"<@{i}>" for i in ids]
    if len(names) <= 1:
        return names[0] if names else "you"
    return ", ".join(names[:-1]) + " and " + names[-1]


def _when(ts: float) -> str:
    return f"<t:{int(ts)}:R> at **{clock.server_clock(ts)}** server time"


# --------------------------------------------------------------------------- send-plan reminders
_POLITE = r"(?:pls|please|plz|can\s+(?:you|u)|could\s+(?:you|u)|hey|yo)"
_BEFORE = r"(?:before(?:hand)?|early|earlier|ahead|prior|b4|in\s+advance)"
_PLAN_REMIND_RE = re.compile(
    rf"^(?:{_POLITE}[\s,]+)*"
    r"(?:remind|ping|alert|notify|set\s+(?:me\s+)?(?:a\s+|the\s+)?reminders?(?:\s+for)?)"
    r"(?!\s*(?:them|all|every\w*|us|team|guys|people|y'?all)\b)\s*"  # who exactly? (the normal reminder path asks)
    r"(?P<who>(?:(?:me|myself|<@!?\d+>)[\s,]*(?:(?:and|&)\s*)?)*)"
    rf"(?:(?P<lead>{rem._PARTS})\s*{_BEFORE}|{_BEFORE})?"
    r"(?:\s*(?:to\s+(?:send|start)|for)?\s*(?:each|every|the|my|all|it)?\s*(?:of\s+them|sends?|starts?|ones?|waves?|times?)?)?"
    r"[\s,.!]*(?:pls|please|plz|thanks|thx|ty)?[\s.!]*$",
    re.IGNORECASE,
)


def plan_lead(text: str) -> tuple[float, list[int], bool] | None:
    """'remind me 5 min before' as a reply to a send plan -> (lead seconds, mentions, include author)."""
    m = _PLAN_REMIND_RE.match(text.strip())
    if not m:
        return None
    lead = rem._seconds(m.group("lead")) if m.group("lead") else DEFAULT_LEAD
    if lead <= 0:
        return None
    who = m.group("who") or ""
    mentions = list(dict.fromkeys(int(x) for x in re.findall(r"<@!?(\d+)>", who)))
    include_author = not mentions or bool(re.search(r"\b(?:me|myself)\b", who, re.IGNORECASE))
    return float(lead), mentions, include_author


def _who_key(user_id: int, mentions: list[int], include_author: bool) -> str:
    """Which players a subscription reminds of the unnamed rows: the key that a new request replaces."""
    ids = set(mentions)
    if include_author or not mentions:
        ids.add(user_id)
    return " ".join(map(str, sorted(ids)))


def _nth(k: int) -> str:
    return {1: "1st", 2: "2nd", 3: "3rd"}.get(k, f"{k}th")


def make_plan_reminders(
    store: Store, plan: Plan, user_id: int, lead: float, now: float, *,
    mentions: list[int] | None = None, include_author: bool = True, source_message_id: int | None = None,
) -> tuple[list[int], str]:
    """One reminder per send in the plan, `lead` seconds before it, for whoever asked.

    Everyone who asks gets their own complete set (two players reminded of the same send at the same
    moment get one message: bot.py merges them), so nobody's reminders depend on someone else's ⏰.
    A new request replaces the same person's earlier one for the same players (e.g. 'remind me 5 min
    before' after ⏰), never anything else.
    """
    mentions = list(mentions or [])
    who = _who_key(user_id, mentions, include_author)
    old = store.get_sub(plan.id, user_id, who)
    # The unnamed rows are the author's villages. A teammate who is named in the list and asks only for
    # themselves gets their own rows, not pings for the author's villages.
    own_only = who == str(user_id) and user_id != plan.author_id and any(r.user_id == user_id for r in plan.rows)
    # which of a player's sends share a second: those go out in this order
    per_second: dict[tuple[int, int], list[int]] = {}
    targets_of = []
    for i, row in enumerate(plan.rows):
        targets = [row.user_id] if row.user_id else [] if own_only else [int(x) for x in who.split()]
        targets_of.append(targets)
        for t in targets:
            per_second.setdefault((round(row.send_ts), t), []).append(i)
    ids, lines, passed = [], [], 0
    for i, row in enumerate(plan.rows):
        targets = targets_of[i]
        if not targets:
            continue
        if row.send_ts <= now:
            passed += 1
            continue
        due = row.send_ts - lead
        soon = due <= now
        if soon:
            due = now + 1
        label = re.sub(r"<@!?\d+>\s*", "", row.label).strip()  # the mention pings them; "nuke"/"A12" stay
        what = f"{row.verb} {label}".strip() + f" at {row.send_clock}"
        same = per_second[(round(row.send_ts), targets[0])]
        if len(same) > 1 and len(targets) == 1:
            what += f" ({_nth(same.index(i) + 1)} of {len(same)} in this second)"
        rid = store.add_reminder(
            plan.guild_id, plan.channel_id, user_id, targets, due, what,
            anchor_ts=row.send_ts, detail=row.detail, plan_id=plan.id, source_message_id=source_message_id,
        )
        ids.append(rid)
        tail = " (less time left than that, so I'll ping right away)" if soon else ""
        lines.append(f"• **{clock.server_clock(due)}** → {what} for {_who(targets, user_id)} (#{rid}){tail}")
    if not ids:
        whose = "Your sends" if own_only else "All the sends"
        return [], f"{whose} in that answer have already passed, so there's nothing to remind about."
    replaced = store.drop_subs([old]) if old else 0
    store.save_sub(PlanSub(plan.id, user_id, who, mentions, include_author, lead, ids, source_message_id))
    noun = "start" if all(r.verb != "send" for r in plan.rows) else "send"
    head = f"⏰ I'll remind {rem._span(lead)} before {f'each {noun}' if len(ids) > 1 else f'the {noun}'}:"
    if replaced:
        head += f" (replaces {replaced} earlier)"
    foot = f"\n-# {passed} already passed, skipped." if passed else ""
    return ids, head + "\n" + "\n".join(lines) + foot


def _relation(r_due: float, anchor_ts: float | None, text: str) -> str:
    """' (2 min before **15:58:51**)' for a reminder that leads up to (or follows) a clock time."""
    if not anchor_ts:
        return ""
    at = clock.server_clock(anchor_ts)
    if at in text:
        return ""
    diff = anchor_ts - r_due
    if abs(diff) < 1:
        return ""
    return f" ({rem._span(diff)} {'before' if diff > 0 else 'after'} **{at}**)"


# --------------------------------------------------------------------------- reminder commands
def _reminders(text: str, ctx: Ctx) -> Reply | None:
    is_cmd = rem.is_list(text) or rem.parse_cancel(text) is not None or rem.is_reminder(text)
    if not is_cmd:
        if rem.is_set_clock(text):
            return Reply(
                f"No need: I always use London time (same as https://time.is/London). "
                f"It's **{clock.server_clock(ctx.now)}** server time now.", "clock",
            )
        if rem.is_clock_question(text):
            return Reply(f"🕰️ It's **{clock.server_clock(ctx.now)}** server time (London).", "clock")
        return None
    if ctx.guild_id is None or ctx.store is None:
        return Reply("Reminders only work in the server's channels, not in DMs.", "reminder", "asks")
    store, gid = ctx.store, ctx.guild_id

    if rem.is_list(text):
        pending = store.pending(gid)
        failed = store.failed_since(gid, ctx.now - 86_400)
        if not pending and not failed:
            return Reply("No reminders pending. 😌", "list")
        lines = [f"**Pending reminders** ({len(pending)}):"] if pending else []
        for r in pending[:25]:
            lines.append(f"• #{r.id} {_when(r.due_ts)} for {_who(r.targets, -1)}: {r.text}{_relation(r.due_ts, r.anchor_ts, r.text)}")
        if len(pending) > 25:
            lines.append(f"…and {len(pending) - 25} more.")
        for r in failed:
            lines.append(f"⚠️ #{r.id} could not be delivered ({r.last_error or 'unknown error'}): {r.text}")
        return Reply("\n".join(lines), "list")

    rid = rem.parse_cancel(text)
    if rid is not None:
        r = store.cancel(gid, rid)
        if not r:
            return Reply(f"I have no pending reminder #{rid}. `billy reminders` shows them.", "cancel", "asks")
        return Reply(
            f"🗑️ Cancelled #{r.id}: **{r.text}** for {_who(r.targets, -1)} at {clock.server_clock(r.due_ts)} "
            f"(set by <@{r.author_id}>).", "cancel",
        )

    if ctx.reply_plan is not None and (lead := plan_lead(text)) is not None:
        seconds, mentions, include_author = lead
        ids, msg = make_plan_reminders(
            store, ctx.reply_plan, ctx.author_id, seconds, ctx.now,
            mentions=mentions, include_author=include_author, source_message_id=ctx.message_id,
        )
        return Reply(msg, "plan_reminder", reminder_ids=ids)

    # Answered late (Billy was restarting): read the reminder as of when it was asked, so "in 20 min" counts
    # from then and a clock time gets the day the player meant. Whatever has passed since goes out right away.
    late = ctx.asked_ts is not None and ctx.asked_ts < ctx.now
    try:
        req = rem.parse_reminder(text, ctx.asked_ts if late else ctx.now)  # type: ignore[arg-type]
    except rem.ReminderError as e:
        if ctx.reply_plan is not None and str(e).startswith("When?"):
            return Reply(
                "For reminders on that answer, reply `billy remind me 5 min before` (or react ⏰ on it for 2 min before).",
                "plan_reminder", "asks",
            )
        return Reply(str(e), "reminder", "asks")
    if late and req.due_ts <= ctx.now:
        at = f"**{clock.server_clock(req.due_ts)}**" + ("" if req.server_clock else ", counted from when you asked")
        req.note = f"That time ({at}) passed while I was away, so I'll ping right away."
        req.due_ts = ctx.now + 1
    targets = list(req.targets)
    if req.include_author:
        targets.append(ctx.author_id)
    targets = list(dict.fromkeys(targets))
    rid = store.add_reminder(
        gid, ctx.channel_id, ctx.author_id, targets, req.due_ts, req.text,
        anchor_ts=req.anchor_ts, source_message_id=ctx.message_id,
    )
    anchor = _relation(req.due_ts, req.anchor_ts, req.text)
    note = f"\n⚠️ {req.note}" if req.note else ""
    return Reply(
        f"⏰ Got it! I'll remind {_who(targets, ctx.author_id)} {_when(req.due_ts)}: **{req.text}**{anchor} (#{rid}){note}",
        "reminder", reminder_ids=[rid],
    )


# --------------------------------------------------------------------------- update messages
_UPDATES_RE = re.compile(
    r"^(?:(?:post|show|send|put)\s+(?:the\s+)?)?updates?(?:\s+(?P<arg>here|in\s+here|in\s+this\s+channel|on|off|stop|none))?$"
)


def _updates(word: str, ctx: Ctx) -> Reply | None:
    """'billy updates here' / 'billy updates off': where Billy says that he has been updated."""
    m = _UPDATES_RE.match(word)
    if not m:
        return None
    if ctx.guild_id is None or ctx.store is None:
        return Reply("That only works in a server channel, not in DMs.", "updates", "asks")
    arg = m.group("arg") or ""
    if arg in ("off", "stop", "none"):
        if ctx.store.del_meta(autodeploy.UPDATES_CHANNEL):
            return Reply("🔕 OK, no more update messages. `billy updates here` turns them back on.", "updates")
        return Reply("Update messages are already off. `billy updates here` turns them on in a channel.", "updates")
    if arg:
        ctx.store.set_meta(autodeploy.UPDATES_CHANNEL, str(ctx.channel_id))
        return Reply(
            "🚀 Done: update messages will appear here. When I've been updated (or an update fails) I'll say so "
            "in this channel, without pinging anyone. `billy updates off` stops them.", "updates",
        )
    where = ctx.store.get_meta(autodeploy.UPDATES_CHANNEL)
    if where:
        return Reply(f"Update messages go to <#{where}>. `billy updates here` moves them, `billy updates off` stops them.",
                     "updates")
    return Reply("Update messages are off. `billy updates here` posts them in this channel.", "updates")


# --------------------------------------------------------------------------- `billy ai`
_AI_RE = re.compile(
    r"^ai(?:\s+(?P<arg>on|off|status|enable|disable|start|stop)|\s+(?P<cmd>model)(?:\s+(?P<model>[\w.-]{1,40}))?)?$"
)


def _ai_model(word: str | None, ctx: Ctx) -> Reply:
    """'billy ai model' (the default model and the choices), 'billy ai model opus' (anyone in the server may set
    it; it's only a setting, so also without a key). Never calls the API."""
    ai = ctx.ai
    store = ctx.store if ctx.store is not None else getattr(ai, "store", None)
    if ai is not None and not ai.configured and ai.start_error:
        later = " AI isn't running right now (`billy ai` says why): this takes effect once it is."
    elif ai is None or not ai.configured:
        later = " AI isn't set up yet (no API key): this takes effect once it is."
    else:
        later = ""
    current = aimod.get_model(store) if store is not None else aimod.DEFAULT_MODEL
    if word is None:
        return Reply("🤖 " + aimod.models_text(current) + ("\n-#" + later if later else ""), "ai")
    if ctx.guild_id is None or store is None:
        return Reply("That only works in a server channel, not in DMs.", "ai", "asks")
    model = aimod.MODEL_WORDS.get(word)
    if model is None:
        return Reply(f"I don't know the model `{word}`. Choose `haiku`, `sonnet` or `opus` (`billy ai model` says what "
                     f"each is for).", "ai", "asks")
    if model == current:
        return Reply(f"My default AI model is already **{aimod.display_name(model)}**.{later}", "ai")
    aimod.set_model(store, word)
    second = aimod.display_name(aimod.second_opinion(model))
    return Reply(f"🤖 Done: my default AI model is now **{aimod.display_name(model)}** ({aimod.MODEL_USE[model]}). "
                 f"{second} gives the second opinion on timing messages. For one message, start it with a model's "
                 f"name: `billy haiku ...`.{later}", "ai")


def _ai_command(word: str, ctx: Ctx) -> Reply:
    """'billy ai' (how it's doing), 'billy ai off' / 'billy ai on' (anyone in the server may switch it), 'billy ai
    model ...'. Never calls the API."""
    m = _AI_RE.match(word)
    if m and m.group("cmd"):
        return _ai_model(m.group("model"), ctx)
    arg = (m.group("arg") if m else None) or "status"
    ai = ctx.ai
    if ai is None:
        current = aimod.get_model(ctx.store) if ctx.store is not None else aimod.DEFAULT_MODEL
        return Reply(aimod.NOT_SET_UP + "\n" + aimod.default_text(current), "ai")
    if not ai.configured:  # no key, or the key is set and the SDK failed to load: summary() says which
        return Reply(ai.summary(), "ai")
    if arg == "status":
        return Reply(ai.summary(), "ai")
    if ctx.guild_id is None:
        return Reply("That only works in a server channel, not in DMs.", "ai", "asks")
    on = arg in ("on", "enable", "start")
    if ai.enabled() == on:
        return Reply(f"AI is already {'on' if on else 'off'}. `billy ai` shows how it's doing.", "ai")
    ai.set_enabled(on)
    if on:
        return Reply("🤖 AI is on again: I double-check timing messages with it and chat with it. "
                     "`billy ai off` switches it off.", "ai")
    return Reply("🔌 AI is off: I use my rules only (and my old small talk). `billy ai on` switches it back on.", "ai")


# --------------------------------------------------------------------------- everything
@dataclass
class Prepared:
    """A message read by the rules. mode: "final" (commands, reminders, and asks the AI can't help with: `reply`
    is the answer), "chat" (no times), "check" (the rules are sure: `reply`, made from `request`), "rescue" (the
    rules ask what a time is: `reply` is that ask) or "search" (`billy search`, no AI: `search` is the query,
    search_reply() asks Discord; `reply` is what Billy says without Discord)."""

    text: str  # without the model's name it may have started with
    mode: str
    reply: Reply | None = None
    request: Request | None = None
    norm: str = ""  # check/rescue: the text as the tokenizer saw it, and its time tokens, for the AI
    tokens: list[Token] = field(default_factory=list)
    model: str | None = None  # the AI model the message named (`billy opus ...`), None: the group's default
    said: str = ""  # the message as written, with the model's name (rescue: _model_or_label)
    search: srch.Query | None = None  # mode "search": what to search for


# "billy opus ...", "billy Sonnet: ...", "billy think hard - ...": only the FIRST word counts (a village or player
# called Opus later in the message is just a name), and only the bare word: followed by a space, the end, or the
# punctuation that may go with it (, : ; ! . -), never "Opus's", "opus/" or "opus)". That punctuation goes with the
# word, then what the trigger itself strips after "billy" (spaces , : !), so the rest is exactly what "billy <rest>"
# would give.
_MODEL_RE = re.compile(r"^(?:(?P<word>haiku|sonnet|opus)|think\s+hard)(?=[\s,:;!.\-]|$)[,:;!.\-]*[\s,:!]*",
                       re.IGNORECASE)


def take_model(text: str) -> tuple[str | None, str]:
    """(the model a message names with its first word, the message without it). 'think hard ...' is Opus. A bare
    name ('billy opus', nothing after it) stays as it is: it's a chat message, to that model."""
    m = _MODEL_RE.match(text)
    if not m:
        return None, text
    model = aimod.MODEL_WORDS[m.group("word").lower()] if m.group("word") else aimod.OPUS
    rest = text[m.end():]
    if not re.search(r"\w", rest):
        return model, text
    return model, rest


# a model's name at the start of a list row's label ("opus A12" is the row "A12" read with the word kept)
_MODEL_LABEL_RE = re.compile(r"^\W*(?:haiku|sonnet|opus|think\s+hard)(?=\W|$)\W*", re.IGNORECASE)


def _rows(req: Request) -> list[tuple[str, str]]:
    return [(" ".join(_MODEL_LABEL_RE.sub("", label).split()).lower(), d) for label, d in req.durations]


def _model_or_label(said: str, text: str, req: Request, pinned: Any = None) -> bool:
    """Might the model's name a list started with be its first row's label ("billy Opus 0:31:37 Suedi 0:23:05 nuke
    lands 23:50:01": the model, and the labels after the times, or the village Opus, and the labels before them)?
    True when the rules read the message with the word kept as text and pair the labels with other times. Only the
    rows count (an unknown word in front may change how the rules read the rest, which is why the word is taken
    off), and only lists: a single time has no label."""
    if said == text or len(req.durations) < 2:
        return False
    try:
        kept = understand(said, pinned=pinned) if pinned is not None else understand(said)
    except Exception:  # noqa: BLE001 - with the word kept the rules can't read it at all: no other reading
        return False
    return _rows(kept) != _rows(req)


def _model_or_label_ask(said: str, text: str, req: Request) -> Reply:
    """The ask for _model_or_label, with the player's own times (nothing computed)."""
    word = " ".join(said[: len(said) - len(text)].strip(" ,:;!.-").split())
    build = req.kind == "build"
    head = f"{'finish' if build else 'land'} {req.target}" if req.target else \
        f"{'started' if build else 'sent'} at {req.sent}"
    return Reply(
        f"🤔 Is `{word}` the AI model or the first village in your list? It changes which name goes with which time. "
        f"Write `billy {word.lower()} {head}, ...` for the model, or `billy {head}, {word} {req.durations[0][1]}, ...` "
        f"for a village. Edit your message and I'll update my answer.",
        "timing", "asks",
    )


def is_chat(text: str) -> bool:
    """Is the message (after "billy") chat: no command, no time (prepare() mode "chat", which sets no reminders and
    makes no send plan)? No side effects."""
    _, rest = take_model(text.strip())
    return _command_kind(rest) is None and not has_time(rest)


def command_kind(text: str) -> str | None:
    """Which rule-based command a message is (in the order route() always checked them), or None for timing
    messages and chat. No side effects: bot.py asks this before it re-reads an edited message."""
    return _command_kind(take_model(text.strip())[1])


def is_search(text: str) -> bool:
    """Is the message (after "billy") a `billy search`, also one too long to read? Only its first word (after a
    model's name) is looked at: bot.py sends these to Discord's search, never to the AI. No side effects."""
    return srch.is_command(take_model(text.strip())[1])


def _command_kind(text: str) -> str | None:
    """command_kind() of a message whose model name (if any) is already removed."""
    text = text.strip()
    word = text.lower().strip(" !?.")
    first = word.split()[0] if word else ""
    # "ping", "ping :)", "ping test"; but "ping me in 20 min" / "ping @Kvis at 20:00" are reminders
    if first == "ping" and not re.search(r"\b(?:me|myself|us|all|every\w*|them)\b|<@|\d", word):
        return "ping"
    if word in ("", "?") or (first in ("help", "commands") and not has_time(text)):
        return "help"
    if word in ("status", "health", "version", "uptime"):
        return "status"
    if len(text) > MAX_INPUT:
        return "too_long"
    if _UPDATES_RE.match(word):
        return "updates"
    if _AI_RE.match(word):
        return "ai"
    if srch.is_command(text):  # before reminders: "billy search remind me" looks for those words
        return "search"
    if (rem.is_list(text) or rem.parse_cancel(text) is not None or rem.is_reminder(text) or rem.is_set_clock(text)
            or rem.is_clock_question(text)):
        return "reminders"
    return None


def _command(kind: str, text: str, ctx: Ctx) -> Reply:
    word = text.lower().strip(" !?.")
    if kind == "ping":
        ms = f" ({ctx.latency_ms} ms)" if ctx.latency_ms is not None else ""
        return Reply(f"Pong! 🏓{ms}", "ping")
    if kind == "help":
        return Reply(HELP_TEXT, "help")
    if kind == "status":
        return Reply(ctx.status() if ctx.status else "I'm running.", "status")
    if kind == "too_long":
        return Reply(f"That's too long for me (max {MAX_INPUT} characters). Can you split it up?", "too_long", "asks")
    if kind == "ai":
        return _ai_command(word, ctx)
    r = _updates(word, ctx) if kind == "updates" else _reminders(text, ctx)
    if r is None:  # can't happen: command_kind() said it is one
        raise RuntimeError(f"no answer for a {kind} command")
    return r


def _timing_ask(e: Exception) -> Reply:
    if isinstance(e, (NotUnderstood, clock.ClockError)):
        return Reply(f"{e}\nTry `billy help` for examples.", "timing", "asks")
    return Reply(f"⚠️ {e}", "timing", "asks")


_TIMING_ERRORS = (NotUnderstood, clock.ClockError, CalcError)


def _placed(ctx: Ctx, now: float) -> float | None:
    """When the player asked, for a timing answer worked out later than that (see Ctx.asked_ts)."""
    return ctx.asked_ts if ctx.asked_ts is not None and ctx.asked_ts < now else None


def _timing_reply(req: Request, now: float, ctx: Ctx, note: str = "") -> Reply:
    """Billy's answer to a request (raises the timing errors). No ⏰ in DMs."""
    hint = ctx.guild_id is not None
    a = compose(req, now, hint=hint, placed=_placed(ctx, now))
    return Reply(a.text + note, "timing", plan=a.rows if hint else [])


def _readable(tokens: list[Token]) -> bool:
    """Can the AI give a valid reading at all? Every time needs seconds or units: a two-part time ("return 9:05",
    which the rules read as M:SS) can't take any role in a reading (ai.to_request), so asking would be wasted."""
    return all(t.has_seconds or t.unit for t in tokens)


def prepare(text: str, ctx: Ctx) -> Prepared:
    """Everything rule-based. Commands and reminders are final here (and set their reminders here). A model's name
    at the start is taken off first: everything reads the rest, exactly as if it hadn't been there."""
    said = text.strip()
    model, text = take_model(said)
    kind = _command_kind(text)
    if kind == "search":  # the model's name means nothing here: a search asks no AI
        return _search_prepared(text, ctx, model, said)
    if kind is not None:
        return Prepared(text, "final", _command(kind, text, ctx), model=model, said=said)
    if not has_time(text):
        return Prepared(text, "chat", model=model, said=said)
    try:
        norm, tokens = time_tokens(text)
    except _TIMING_ERRORS as e:  # how a time is written (dotted, am/pm, "+1s", ...): no reading can fix that
        return Prepared(text, "final", _timing_ask(e), model=model, said=said)
    try:
        req = understand(text)
    except NotUnderstood as e:
        if not e.rescuable:  # something is missing or unclear (a countdown, HIS times, no seconds): Billy asks
            return Prepared(text, "final", _timing_ask(e), model=model, said=said)
        # only which time is which: two AI readings that agree may answer it
        return Prepared(text, "rescue", _timing_ask(e), norm=norm, tokens=tokens, model=model, said=said)
    except _TIMING_ERRORS as e:
        return Prepared(text, "final", _timing_ask(e), model=model, said=said)
    if _model_or_label(said, text, req):  # "Opus 0:31:37 Suedi 0:23:05 ...": the model, or the village Opus?
        return Prepared(text, "final", _model_or_label_ask(said, text, req), model=model, said=said)
    try:
        reply = _timing_reply(req, ctx.now, ctx)
    except _TIMING_ERRORS as e:  # e.g. a clock reading the clock change skips: the AI can't help
        return Prepared(text, "final", _timing_ask(e), model=model, said=said)
    if not _readable(tokens):
        return Prepared(text, "final", reply, model=model, said=said)  # e.g. `follow home: ... return 9:05, my travel 7:29`
    return Prepared(text, "check", reply, request=req, norm=norm, tokens=tokens, model=model, said=said)


def _search_prepared(text: str, ctx: Ctx, model: str | None, said: str) -> Prepared:
    """`billy search ...` read: a query for search_reply(), or final (the usage text, or an ask with an example)."""
    try:
        query = srch.parse(text, ctx.now, ctx.author_id)
    except srch.Unclear as e:
        return Prepared(text, "final", Reply(str(e), "search", "asks"), model=model, said=said)
    if query is None:
        return Prepared(text, "final", Reply(srch.USAGE, "search"), model=model, said=said)
    return Prepared(text, "search", Reply(srch.RULES_ONLY, "search"), model=model, said=said, search=query)


def rules_reply(prepared: Prepared, ctx: Ctx) -> Reply:
    """The answer without AI."""
    if prepared.mode == "chat":
        return Reply(chat(prepared.text, ctx.author_name) or "Not sure what you mean 🤔 Try `billy help`.", "smalltalk")
    if prepared.reply is None:  # can't happen: every other mode has one
        raise RuntimeError(f"no reply for a {prepared.mode} message")
    return prepared.reply


def needs_ai(prepared: Prepared) -> bool:
    """Would finish() ask the AI about this message (when it's available)?"""
    return prepared.mode in ("chat", "check", "rescue")


def route(text: str, ctx: Ctx) -> Reply:
    """What Billy answers with his rules alone."""
    return rules_reply(prepare(text, ctx), ctx)


# --------------------------------------------------------------------------- billy search
# bot.py searches Discord's message history: (the query, the Ctx) -> the hits that passed its permissions catch
# (search.Results), or the stats (search.Stats). It raises search.Problem with Billy's reply when Discord says no,
# or when the player has to fix something (a name or a channel Billy doesn't know).
SearchProvider = Callable[[srch.Query, Ctx], Awaitable["srch.Results | srch.Stats"]]


async def search_reply(prepared: Prepared, ctx: Ctx, provider: SearchProvider | None) -> Reply:
    """`billy search`: Discord's own search, no AI (the AI switch, budget and models don't matter). The per-player
    limit, then the provider within a deadline; every failure is a reply in Billy's words (never the small talk,
    never a crash)."""
    query = prepared.search
    if query is None or provider is None:  # not a search, or no Discord (can't happen in bot.py)
        return rules_reply(prepared, ctx)
    if ctx.guild_id is None:
        return Reply(srch.DM_TEXT, "search")
    kind, limit = ("search_stats", srch.STATS_LIMIT) if query.stats else ("search", srch.SEARCH_LIMIT)
    try:
        allowed = ctx.store is None or ctx.store.take_limit(ctx.author_id, kind, limit, srch.SEARCH_WINDOW, ctx.now)
    except Exception:  # noqa: BLE001 - the database (full, locked): a reply in Billy's words, as for any failure
        log.exception("Could not check the search limit for message %s", ctx.message_id)
        return Reply(srch.BROKEN, "search")
    if not allowed:
        return Reply(srch.over_limit(query.stats), "search")
    try:
        found = await asyncio.wait_for(provider(query, ctx), srch.STATS_TIMEOUT if query.stats else srch.SEARCH_TIMEOUT)
        now = ctx.clock() if ctx.clock is not None else ctx.now
        if isinstance(found, srch.Stats):
            return Reply(srch.stats_text(found, now), "search")
        return Reply(srch.results_text(query, found, now), "search")
    except srch.Problem as e:
        if e.ask:  # a name or channel to fix, found out before Discord was asked: it doesn't count
            _give_back(ctx, kind)
        return Reply(str(e), "search", "asks" if e.ask else "answer")
    except asyncio.TimeoutError:
        return Reply(srch.TOO_SLOW, "search")
    except Exception:  # noqa: BLE001 - a search never breaks Billy
        log.exception("Search for message %s failed", ctx.message_id)
        return Reply(srch.BROKEN, "search")


def _give_back(ctx: Ctx, kind: str) -> None:
    """Undo this message's use of a per-player limit (it turned out not to count)."""
    if ctx.store is None:
        return
    try:
        ctx.store.give_back(ctx.author_id, kind, ctx.now)
    except Exception:  # noqa: BLE001 - the use just keeps counting
        log.exception("Could not give back the %s limit for message %s", kind, ctx.message_id)


ContextProvider = Callable[[], Awaitable[list[str]]]
# bot.py reads the chat history: (hours back, the Ctx) -> the log of every channel that both Billy and the asking
# player can read (billy.history), or None if it couldn't. It may raise history.HistoryError(why).
HistoryProvider = Callable[[int, Ctx], Awaitable["hist.History | None"]]
CONTEXT_TIMEOUT = 10  # seconds to read the recent messages for a chat answer
HISTORY_TIMEOUT = hist.READ_TIMEOUT + 15  # seconds: the provider gives up by itself after READ_TIMEOUT
RESCUE_NOTE = "-# 🤖 My rules weren't sure, so I had two AI models read it. They agree, but check the times above."
CHECK_TIMEOUT_NOTE = "-# 🤖 The AI double-check took too long, so this answer is from my rules alone."
RESCUE_TIMEOUT_NOTE = "-# 🤖 The AI took too long to read it, so I'm asking."
_CIRCLED = "①②③④⑤"
HISTORY_DM = "I can only read back through the server's channels when you ask me in the server."
HISTORY_UNSAFE = "🤔 I couldn't answer that safely. Try asking in other words."
HISTORY_BUSY = "I'm already reading back through the chat for someone else. Ask me again in a minute."
HISTORY_BUSY_YOU = "I'm still reading back through the chat for your other question. Ask me again in a minute."


async def finish(prepared: Prepared, ctx: Ctx, ai: Any = None, context_provider: ContextProvider | None = None,
                 history_provider: HistoryProvider | None = None) -> Reply:
    """The AI part. Whenever the AI is unavailable (no key, off, over budget, the breaker open, a failed call, an
    unusable answer, the deadline), this is exactly the rules' answer (after the deadline, with a note saying so).
    The AI never computes or changes a time, and no AI-written text ever goes into a timing answer: Billy's own
    maths and words do."""
    if not needs_ai(prepared) or ai is None or not ai.available():
        return rules_reply(prepared, ctx)
    try:
        if prepared.mode == "chat":
            if not ai.available("chat"):  # the money for chat is used up (the rest is kept for timing checks)
                return rules_reply(prepared, ctx)
            return await _chat(prepared, ctx, ai, context_provider, history_provider)
        return await _timing(prepared, ctx, ai)
    except Exception:  # noqa: BLE001 - the AI part never breaks an answer
        log.exception("AI step failed; answering with the rules")
        return rules_reply(prepared, ctx)


def _send_soon(prepared: Prepared, ctx: Ctx) -> bool:
    """Does the rules' answer have a send (or a build start) due within URGENT_WINDOW seconds, at the bot's clock?
    Worked out from their request: an answer in a DM has no ⏰ plan rows."""
    if prepared.request is None:
        return False
    now = ctx.clock() if ctx.clock is not None else ctx.now
    try:
        with _guard(ctx):
            rows = compose(prepared.request, now, hint=True, placed=_placed(ctx, now)).rows
    except Exception:  # noqa: BLE001 - can't tell: the normal deadline
        return False
    return any(row.send_ts - now <= aimod.URGENT_WINDOW for row in rows)


def _noted(reply: Reply, note: str) -> Reply:
    return replace(reply, text=f"{reply.text}\n{note}")


async def _timing(prepared: Prepared, ctx: Ctx, ai: Any) -> Reply:
    """The check or the rescue, both readings under one deadline: URGENT_DEADLINE when the rules' answer has a send
    due within URGENT_WINDOW (only a check has an answer), else CHECK_DEADLINE. When it passes, the AI work still
    running is cancelled (each call it cuts off is recorded) and Billy answers without the AI, with a note: the
    rules' answer worked out again now, or (rescue) their ask."""
    deadline = aimod.Deadline(urgent=prepared.mode == "check" and _send_soon(prepared, ctx))
    work = _check(prepared, ctx, ai, deadline) if prepared.mode == "check" else _rescue(prepared, ctx, ai, deadline)
    try:
        return await deadline.run(work)
    except asyncio.TimeoutError:
        if not deadline.passed():  # some other timeout: finish() answers with the rules
            raise
    log.warning("AI %s of message %s took over %s s; %s", prepared.mode, ctx.message_id, deadline.seconds,
                "answering with the rules alone" if prepared.mode == "check" else "asking")
    if prepared.mode == "check":
        return _noted(_fresh(prepared, ctx), CHECK_TIMEOUT_NOTE)
    return _noted(rules_reply(prepared, ctx), RESCUE_TIMEOUT_NOTE)


def _usable(ext: aimod.Extraction | None, prepared: Prepared) -> tuple[bool, Request | None]:
    """(answered, reading). answered: the model's extraction is either ambiguous or a valid reading (an unusable
    one counts as no answer). reading: the valid, unambiguous reading."""
    if ext is None:
        return False, None
    if ext.ambiguous:
        return True, None
    req = aimod.to_request(ext, prepared.tokens, prepared.norm)
    return req is not None, req


def _readers(prepared: Prepared, ai: Any) -> tuple[str, str]:
    """(the first reader of a timing message: the model it named, else the group's default; the second opinion:
    always a different model)."""
    first = prepared.model or ai.model()
    return first, aimod.second_opinion(first)


async def _check(prepared: Prepared, ctx: Ctx, ai: Any, deadline: aimod.Deadline | None = None) -> Reply:
    """The rules are sure. The first model agrees (or gives no usable answer) -> the rules' answer. It disagrees or
    isn't sure -> a different model reads the message on its own: it agrees with the rules (or gives no usable
    answer, also when the deadline cuts it off) -> the rules' answer, else Billy asks."""
    rules = prepared.request
    if rules is None or prepared.reply is None:
        return rules_reply(prepared, ctx)
    first_model, second_model = _readers(prepared, ai)
    kw = {"purpose": "check", "message_id": ctx.message_id, "user_id": ctx.author_id, "deadline": deadline}
    first = await ai.extract(first_model, prepared.norm, prepared.tokens, **kw)
    answered, first_req = _usable(first, prepared)
    if not answered or (first_req is not None and aimod.same_reading(first_req, rules)):
        return _fresh(prepared, ctx)

    def no_second_answer() -> None:
        log.warning("AI check: %s read message %s differently (%s) and the second model (%s) gave no answer; "
                    "answering with the rules", first_model, ctx.message_id, _words(first_req), second_model)

    try:
        second = await ai.extract(second_model, prepared.norm, prepared.tokens, **kw)
    except asyncio.CancelledError:
        if deadline is not None and deadline.passed():  # cut off: no answer, so the rules' (_timing adds the note)
            no_second_answer()
        raise
    answered, second_req = _usable(second, prepared)
    if not answered:
        no_second_answer()
        return _fresh(prepared, ctx)
    if second_req is not None and aimod.same_reading(second_req, rules):
        return _fresh(prepared, ctx)
    log.info("AI check: asking about message %s (rules: %s; %s: %s; %s: %s)", ctx.message_id, aimod.describe(rules),
             first_model, _words(first_req), second_model, _words(second_req))
    return _two_ways(rules, [first_req, second_req])


def _guard(ctx: Ctx) -> ContextManager[Any]:
    return ctx.guard() if ctx.guard is not None else contextlib.nullcontext()


def _fresh(prepared: Prepared, ctx: Ctx) -> Reply:
    """The rules' answer to a message they read with confidence, worked out again now: the AI may have taken a
    minute, and the countdown, the "that was ..." warning and the ⏰ plan must be about the moment it's posted
    (exactly what route() would answer then)."""
    if ctx.clock is None or prepared.request is None or prepared.reply is None:
        return rules_reply(prepared, ctx)
    with _guard(ctx):
        try:
            return _timing_reply(prepared.request, ctx.clock(), ctx)
        except _TIMING_ERRORS as e:
            return _timing_ask(e)


def _words(req: Request | None) -> str:
    return aimod.describe(req) if req is not None else "not sure"


def _two_ways(rules: Request, others: list[Request | None]) -> Reply:
    """'I can read this two ways': the readings in words, with only the player's own times (no computed result,
    nothing bold: a player in a hurry must not copy the wrong one), and how to make it clear."""
    readings = [rules]
    for r in others:
        if r is not None and not any(aimod.same_reading(r, x) for x in readings):
            readings.append(r)
    if len(readings) == 1:
        head = "🤔 I'm not sure I read this right. My reading:"
    elif len(readings) == 2:
        head = "🤔 I can read this two ways:"
    else:
        head = f"🤔 I can read this {len(readings)} ways:"
    lines = [head] + [f"{_CIRCLED[i]} {aimod.describe(r)}" for i, r in enumerate(readings)]
    kinds = {r.kind for r in readings}
    if "follow" in kinds:
        tip = "To make it clear, write it like `follow home: he hits HH:MM:SS, return H:MM:SS, my travel H:MM:SS`."
    elif kinds == {"build"}:
        tip = ("To make it clear, write `finish` before the finish time (or `start at` before a start time) and "
               "`build time` before build times.")
    else:
        tip = ("To make it clear, write `land` before the landing time (or `sent at` before a send time) and "
               "`travel` before travel times.")
    lines += [tip, "Edit your message and I'll update my answer."]
    return Reply("\n".join(lines), "timing", "asks")


def _rescuable(ext: aimod.Extraction | None, prepared: Prepared) -> Request | None:
    """A reading that may answer a message the rules asked about: valid, unambiguous, every time used (no
    "ignore"), and as clear as the rules want a guessed reading to be: the landing/send time looks like a clock
    (two-digit hours, not written with units) and no travel time does."""
    if ext is None or ext.ambiguous or any(t.role == "ignore" for t in ext.times):
        return None
    req = aimod.to_request(ext, prepared.tokens, prepared.norm)
    if req is None:
        return None
    for t in ext.times:
        tok = prepared.tokens[t.index - 1]
        if t.role in aimod.CLOCK_ROLES and not tok.looks_like_clock:
            return None
        if t.role in aimod.DURATION_ROLES and tok.looks_like_clock:
            return None
    return req


def _could_rescue(tokens: list[Token]) -> bool:
    """Could any reading pass _rescuable()? Every time must be able to take a role (seconds or units), one must
    look like a clock (and not be written with units: "19h04" is a travel time to the rules) and one must be able
    to be a travel time without looking like a clock. Saves the call."""
    return (_readable(tokens) and any(t.looks_like_clock and not t.unit for t in tokens)
            and any((t.has_seconds or t.unit) and not t.looks_like_clock for t in tokens))


async def _rescue(prepared: Prepared, ctx: Ctx, ai: Any, deadline: aimod.Deadline | None = None) -> Reply:
    """The rules ask which time is which. Both models, each on its own, give the same clear reading (the same role
    for every time) -> the rules read the message again with those roles: everything else they check still asks
    (a countdown, HIS travel time, "a second after", ...), and the list labels and the tense are their own, never
    one model's. Then it's answered (Billy's maths, plan and ⏰ as usual) plus a note. Anything else -> the ask."""
    ask = prepared.reply
    if ask is None or not _could_rescue(prepared.tokens):
        return ask if ask is not None else rules_reply(prepared, ctx)
    first_model, second_model = _readers(prepared, ai)
    if first_model == second_model:  # two readings by one model are no second opinion: never a rescue
        log.error("AI rescue: both readings would be by %s; keeping the ask", first_model)
        return ask
    kw = {"purpose": "rescue", "message_id": ctx.message_id, "user_id": ctx.author_id, "deadline": deadline}
    fast_ext = await ai.extract(first_model, prepared.norm, prepared.tokens, **kw)
    fast = _rescuable(fast_ext, prepared)
    if fast is None:
        return ask
    strong_ext = await ai.extract(second_model, prepared.norm, prepared.tokens, **kw)
    strong = _rescuable(strong_ext, prepared)
    if (strong is None or not aimod.same_reading(fast, strong) or fast.sent_past != strong.sent_past
            or aimod.rule_roles(fast_ext) != aimod.rule_roles(strong_ext)):
        return ask
    with _guard(ctx):
        try:
            req = understand(prepared.text, pinned=aimod.rule_roles(strong_ext))
        except Exception as e:  # noqa: BLE001 - the rules still see a problem (or can't take the reading): ask
            log.info("AI rescue: the rules still ask about message %s with the models' reading (%s): %s",
                     ctx.message_id, aimod.describe(strong), e)
            return ask
        if not aimod.same_reading(req, strong) or req.sent_past != strong.sent_past:
            log.info("AI rescue: the rules read message %s differently with the models' roles (%s vs %s)",
                     ctx.message_id, aimod.describe(req), aimod.describe(strong))
            return ask
        if _model_or_label(prepared.said or prepared.text, prepared.text, req, aimod.rule_roles(strong_ext)):
            return _model_or_label_ask(prepared.said, prepared.text, req)
        try:
            reply = _timing_reply(req, ctx.clock() if ctx.clock is not None else ctx.now, ctx, f"\n{RESCUE_NOTE}")
        except _TIMING_ERRORS:
            return ask
    log.info("AI rescue: answered message %s as %s", ctx.message_id, aimod.describe(req))
    return reply


# What only Billy's own timing answers look like (reply.py), in any wording: "... at exactly", a send/landing list,
# a heading with a time, a time in bold. A chat or history reply that has any of it is not posted, so no AI text
# (e.g. obeying an instruction someone planted in the channel) can pass for a computed send time.
_ANSWER_LOOK = re.compile(
    r"\b(?:sen[dt]|sending|lands?|landing|arrives?|arriving|finish(?:es|ing)?|start(?:s|ing)?|build(?:ing)?|built)"
    r"\s+at\W*exactly"
    r"|\b(?:send|landing)\s+list\*\*"
    r"|^\s*#{1,3}\s.*\d{1,2}:\d\d:\d\d"
    r"|\*\*[^*\n]*\d{1,2}:\d\d:\d\d[^*\n]*\*\*",
    re.IGNORECASE | re.MULTILINE,
)
_CLOCK_RE = re.compile(r"(?<![\d:])(\d{1,2}):(\d\d):(\d\d)(?![\d:])")
_COMMAND_SPAN_RE = re.compile(r"`billy\s[^`\n]*`", re.IGNORECASE)  # `billy def must land ...`: Billy does the maths


def looks_like_an_answer(text: str) -> bool:
    return bool(_ANSWER_LOOK.search(text))


def _seconds(text: str) -> set[int]:
    return {int(h) * 3600 + int(m) * 60 + int(s) for h, m, s in _CLOCK_RE.findall(text)}


def new_times(reply: str, *sources: str) -> set[int]:
    """The times with seconds (as seconds) in an AI reply that none of the sources has (the message, the chat it
    saw): the model's own arithmetic, whatever the wording, so such a reply is never posted. "03:06:08" is
    "3:06:08". Times in a `billy ...` command don't count: running it makes Billy do the maths."""
    return _seconds(_COMMAND_SPAN_RE.sub(" ", reply)) - _seconds("\n".join(sources))


async def _chat(prepared: Prepared, ctx: Ctx, ai: Any, context_provider: ContextProvider | None,
                history_provider: HistoryProvider | None = None) -> Reply:
    """Small talk and questions: the model the message named answers, else the group's default (which may hand a
    hard one to Opus, unless Opus is the default). A question about the past (the model asks for history_hours)
    is answered from the chat history instead. Falls back to the canned small talk."""
    text = prepared.text
    context: list[str] = []
    if context_provider is not None:
        try:
            context = list(await asyncio.wait_for(context_provider(), CONTEXT_TIMEOUT))
        except Exception:  # noqa: BLE001 - answering without the recent messages is fine
            log.warning("Could not read the recent messages for a chat answer")
    kw = {"user_id": ctx.author_id, "message_id": ctx.message_id}
    named = prepared.model
    model = named or ai.model()
    can_escalate = named is None and model != aimod.OPUS
    if named is not None and ai.available("chat"):
        # A model the player named that could cost more than what's left isn't asked (AI.chat): said, not the small
        # talk. The default model still fits: it's on in `billy status` only while it does (AI.chat_paused).
        most, (left, which) = ai.chat_worst_case(named, text, context, ctx.author_name), ai.budget_left()
        if most > left:
            cost, kept = aimod.money_over(most, left)
            return Reply(f"An answer from {aimod.display_name(named)} could cost up to {cost}, more than the AI "
                         f"budget left {which} ({kept}). Ask again without naming a model: "
                         f"{aimod.display_name(ai.model())} answers then.", "chat")
    r = await ai.chat(model, text, context, ctx.author_name, can_escalate=can_escalate, **kw)
    if r is not None and r.history_hours > 0:  # its reply isn't posted: the answer comes from the history
        return await _history(prepared, ctx, ai, history_provider, r.history_hours, named or aimod.OPUS)
    reply = r.text if r is not None else ""
    if r is not None and r.escalate and can_escalate:
        r2 = await ai.chat(aimod.OPUS, text, context, ctx.author_name, can_escalate=False, **kw)
        if r2 is not None and r2.history_hours > 0:
            return await _history(prepared, ctx, ai, history_provider, r2.history_hours, aimod.OPUS)
        if r2 is not None and r2.text.strip():
            reply = r2.text
    reply = (reply or "").strip()
    if not reply:
        return rules_reply(prepared, ctx)
    if looks_like_an_answer(reply):
        log.warning("AI chat reply to message %s looked like a timing answer; using the small talk", ctx.message_id)
        return rules_reply(prepared, ctx)
    if new_times(reply, text, *context):
        log.warning("AI chat reply to message %s had a time that isn't in the chat; using the small talk",
                    ctx.message_id)
        return rules_reply(prepared, ctx)
    if len(reply) > aimod.MAX_CHAT_REPLY:
        reply = reply[: aimod.MAX_CHAT_REPLY - 1].rstrip() + "…"
    return Reply(reply, "chat")


HISTORY_FAILED = "I couldn't read back through the chat just now ({reason}). Try again in a minute."


def _channels(n: int) -> str:
    return f"{n} channel{'s' if n != 1 else ''}"


def _some(names: list[str], most: int = 3) -> str:
    """'#a, #b, #c and 2 more'."""
    shown = ", ".join(names[:most])
    return shown + (f" and {len(names) - most} more" if len(names) > most else "")
HISTORY_MAX_REPLY = 1990  # characters, the answer and its footer: one Discord message


def _history_reason(error: str | None) -> str:
    """A failed history call's reason in a few words a player can read."""
    e = (error or "").lower()
    if "timeout" in e:
        return "the AI took too long"
    if e == "refusal":
        return "the AI wouldn't answer it"
    if "ratelimit" in e or "overloaded" in e or "529" in e:
        return "the AI is busy"
    if "unavailable" in e or "spendlimit" in e:
        return "the AI isn't available"
    if e.startswith("stop:"):
        return "the answer got too long"
    return "an AI error"


async def _history(prepared: Prepared, ctx: Ctx, ai: Any, provider: HistoryProvider | None, hours: int,
                   model: str) -> Reply:
    """A question about the past: read the channels both Billy and the player can read (the provider, bot.py),
    then `model` answers from that log alone. One at a time per server. Every failure says so (never small talk,
    never the first reply)."""
    if ctx.guild_id is None:
        return Reply(HISTORY_DM, "history")
    try:
        if provider is None:
            return Reply(HISTORY_FAILED.format(reason="I can't read the channels here"), "history")
        # One at a time per server, from reading the channels to the answer (a busy server isn't read twice at
        # once): another one is told to ask again, and it doesn't count towards the player's limit.
        with ai.history_slot(ctx.guild_id, ctx.author_id) as reading_for:
            if reading_for is not None:
                return Reply(HISTORY_BUSY_YOU if reading_for == ctx.author_id else HISTORY_BUSY, "history")
            return await _history_answer(prepared, ctx, ai, provider, hours, model)
    except Exception:  # noqa: BLE001 - a question about the past never gets the small talk
        log.exception("History question %s failed", ctx.message_id)
        return Reply(HISTORY_FAILED.format(reason="something went wrong"), "history")


def _chat_budget(ai: Any) -> Reply:
    """The money for chat and questions about the past is used up (the rest is kept for timing checks)."""
    lane = ai.chat_paused()
    if lane is None:  # back already (a new day began meanwhile)
        return Reply(HISTORY_FAILED.format(reason="the AI isn't available"), "history")
    return Reply(aimod.chat_budget_text(*lane), "history")


def _left_out(chat_log: hist.History) -> str:
    """What a reply with nothing found says about the channels left out. "Ask me there" only where that helps: not
    for a channel whose older messages not everyone who can see it may read (the asking channel itself too)."""
    words = ""
    if chat_log.here_unquoted:
        words += " I don't quote this channel's older messages here: not everyone who can see it can read them."
    if chat_log.unquoted:
        them = "it" if chat_log.unquoted == 1 else "them"
        words += (f" I left out {_channels(chat_log.unquoted)} whose older messages not everyone who can see {them} "
                  f"can read.")
    if chat_log.left_out:
        also = " also" if chat_log.unquoted else ""
        words += (f" I{also} left out {_channels(chat_log.left_out)} that not everyone here can see: ask me there if "
                  f"it's about them.")
    return words


async def _history_answer(prepared: Prepared, ctx: Ctx, ai: Any, provider: HistoryProvider, hours: int,
                          model: str) -> Reply:
    """_history, with the server's turn held."""
    hours = max(1, min(hist.MAX_HOURS, int(hours)))
    if ai.chat_paused() is not None:  # before the limit: this one doesn't count towards it
        return _chat_budget(ai)
    if not ai.history_allowed(ctx.author_id):
        return Reply(f"You've asked me {aimod.HISTORY_LIMIT} questions about the past in the last hour. "
                     "Give it a little while, then ask again.", "history")
    try:
        chat_log = await asyncio.wait_for(provider(hours, ctx), HISTORY_TIMEOUT)
    except hist.HistoryError as e:
        return Reply(HISTORY_FAILED.format(reason=str(e) or "a Discord error"), "history")
    except asyncio.TimeoutError:
        return Reply(HISTORY_FAILED.format(reason="reading the channels took too long"), "history")
    except Exception as e:  # noqa: BLE001
        log.exception("Could not read the chat history for message %s", ctx.message_id)
        return Reply(HISTORY_FAILED.format(reason=f"a Discord error: {type(e).__name__}"), "history")
    if chat_log is None:
        return Reply(HISTORY_FAILED.format(reason="a Discord error"), "history")
    if chat_log.messages == 0:
        when = "hour" if hours == 1 else f"{hours} hours"
        return Reply(f"I found no messages from the last {when} in the channels we can both see.{_left_out(chat_log)}",
                     "history")
    turn = aimod.history_turn(prepared.text, chat_log, ctx.author_name)
    cost = ai.history_estimate(model, turn)
    left, which = ai.budget_left()  # what's left for chat and questions about the past
    if cost > left:
        if ai.chat_paused() is not None:  # used up while the channels were read
            return _chat_budget(ai)
        said, kept = aimod.money_over(cost, left)
        return Reply(f"That would cost about {said}, more than the AI budget left {which} ({kept}).", "history")
    most = ai.history_worst_case(model, turn)
    if most > left:  # the call is made only when its worst case fits: the rest is kept for timing checks
        said, kept = aimod.money_over(most, left)
        return Reply(f"That could cost up to {said}, more than the AI budget left {which} ({kept}).", "history")
    ans = await ai.history(model, turn, message_id=ctx.message_id, user_id=ctx.author_id)
    if ans.error == aimod.CHAT_BUDGET:
        return _chat_budget(ai)
    text = (ans.text or "").strip()
    if ans.error is not None or not text:
        return Reply(HISTORY_FAILED.format(reason=_history_reason(ans.error)), "history")
    if looks_like_an_answer(text):
        log.warning("AI history answer to message %s looked like a timing answer; not posted", ctx.message_id)
        return Reply(HISTORY_UNSAFE, "history")
    if new_times(text, chat_log.body, prepared.text):
        log.warning("AI history answer to message %s had a time that isn't in the chat log; not posted",
                    ctx.message_id)
        return Reply(HISTORY_UNSAFE, "history")
    n, k = chat_log.messages, len(chat_log.channels)
    footer = (f"-# 📜 Read {n} message{'s' if n != 1 else ''} in {_channels(k)} since "
              f"{hist.short_stamp(chat_log.start)} • {aimod.display_name(ans.model)}"
              + (" (older ones didn't fit)" if chat_log.cut else ""))
    if chat_log.not_read:
        footer += " • couldn't read " + _some(chat_log.not_read)
    if chat_log.here_unquoted:
        footer += " • not this channel's older messages (not everyone here can read them)"
    if chat_log.unquoted:
        footer += f" • left out {_channels(chat_log.unquoted)} whose history not everyone can read"
    if chat_log.left_out:
        footer += f" • left out {_channels(chat_log.left_out)} not everyone here can see"
    room = HISTORY_MAX_REPLY - len(footer) - 1
    if len(text) > room:
        text = text[: room - 1].rstrip() + "…"
    return Reply(f"{text}\n{footer}", "history")
