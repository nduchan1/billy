"""Optional AI for Billy, on the group's own Anthropic API key (ANTHROPIC_API_KEY in /opt/billy/.env).

Three uses (router.finish decides when):
- Timing messages: a model only CLASSIFIES the time tokens that Billy's own tokenizer found (which is the landing
  time, which are travel times, and so on), and when that disagrees with the rules a DIFFERENT model reads it on
  its own. Billy builds the request from a reading (to_request) and still computes every time himself
  (reply.compose).
- Chat: messages that are not commands, reminders or timing get an answer in Billy's persona.
- Questions about the past ("what did we decide yesterday?"): the chat model asks for the chat history, bot.py
  reads it (billy/history.py) and a model answers from that log.

Three models: Haiku, Sonnet (the default) and Opus. The group's default is a setting (`billy ai model opus`), and
one message can name its own (`billy opus ...`, router.take_model).

Without a key, switched off (`billy ai off`), over budget, while the circuit breaker is open (the API kept failing),
or when a call fails, the AI is simply unavailable and Billy does what he did without it. Part of the budget is
kept for timing checks: chat and questions about the past stop before the limit. No discord here, and `anthropic`
is imported only when a Backend is made, so the router and the tests never need it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import re
import statistics
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field, fields
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Iterator, TypeVar

from billy import ai_prompts
from billy import history as hist
from billy.store import Store
from billy.timecalc import CalcError, parse_clock, parse_duration
from billy.understand import TIME_RE, Request, Token

log = logging.getLogger("billy")

HAIKU = "claude-haiku-5-5"
SONNET = "claude-sonnet-5-5"
OPUS = "claude-opus-5-5"
MODEL_WORDS = {"haiku": HAIKU, "sonnet": SONNET, "opus": OPUS}  # what players write: `billy opus ...`
DEFAULT_MODEL = SONNET
MODEL_KEY = "ai_model"  # meta key: the group's default model as a word (`billy ai model ...`); sonnet when missing
# what each is for (`billy ai`, `billy ai model`)
MODEL_USE = {
    HAIKU: "fastest and cheapest, for quick chat",
    SONNET: "the everyday default: good answers, quick",
    OPUS: "the strongest, for strategy, plans and hard questions (slower, costs more)",
}
FALLBACK_MODELS = (SONNET, OPUS)  # a refusal is retried server-side (Haiku has no server-side fallback)
FALLBACK_BETA = "server-side-fallback-2026-07-01"  # with fallbacks="default"
# With fallbacks="default" a refusal is retried once, on the model Anthropic recommends for its category, and both
# attempts are billed (worst_case counts the retry)
FALLBACK_ATTEMPTS = 1
ENABLED = "ai_enabled"  # meta key: "0" = switched off with `billy ai off` (on when missing)


def second_opinion(model: str) -> str:
    """The model that reads a timing message on its own when the first reading disagrees with the rules: always
    a different one (Opus, or Sonnet when Opus read it first)."""
    return SONNET if model == OPUS else OPUS


def get_model(store: Store) -> str:
    """The group's default model (`billy ai model`): Sonnet unless set."""
    return MODEL_WORDS.get((store.get_meta(MODEL_KEY) or "").strip().lower(), DEFAULT_MODEL)


def set_model(store: Store, word: str) -> str:
    model = MODEL_WORDS[word.lower()]
    store.set_meta(MODEL_KEY, word.lower())
    return model


@dataclass(frozen=True)
class Price:
    """USD per million tokens."""

    input: float
    output: float
    cache_write: float  # 5-minute cache writes (the only kind Billy makes)
    cache_read: float


# Anthropic's list prices for these models, checked 2026-12 (USD per million tokens; 5-minute cache writes).
PRICES = {
    HAIKU: Price(0.10, 0.50, 0.125, 0.01),  # prompts of at most LONG_PROMPT tokens (LONG_PRICES above that)
    SONNET: Price(2.00, 10.00, 2.50, 0.10),
    OPUS: Price(4.00, 20.00, 5.00, 0.20),
}
LONG_PROMPT = 100_000  # tokens in the prompt (input + cache read + cache write)
LONG_PRICES = {HAIKU: Price(0.50, 2.50, 0.625, 0.05)}  # Haiku 5.5 has a second rate card for longer prompts
CHARS_PER_TOKEN = 3.5  # a fair guess at a prompt's tokens (what Billy says a history question would cost)
WORST_CHARS_PER_TOKEN = 2.0  # a generous one (what's held back from the budget while a call runs)
# the dearest price per kind of token in the tables: what a server-side retry is reckoned at in worst_case (it may
# run on a model Billy doesn't know, which price_of books at Opus's prices)
DEAREST = Price(**{f.name: max(getattr(p, f.name) for p in (*PRICES.values(), *LONG_PRICES.values()))
                   for f in fields(Price)})
# A chat call's user turn is at most this long (chat_turn): the message (router.MAX_INPUT, 1,800 characters), the
# recent messages (bot.CONTEXT_MESSAGES of at most bot.CONTEXT_CHARS, 10 of 300) and the player's name
CHAT_TURN_CHARS = 6000


@dataclass(frozen=True)
class CallSpec:
    model: str
    effort: str  # output_config.effort: the models think adaptively, effort sets how much
    max_tokens: int  # thinking counts towards it
    timeout: float  # seconds per attempt (the SDK retries twice)


def _specs(*rows: tuple[str, str, int, float]) -> dict[str, CallSpec]:
    return {model: CallSpec(model, effort, max_tokens, timeout) for model, effort, max_tokens, timeout in rows}


# per job and model: effort, max_tokens, timeout
EXTRACT_CALLS = _specs((HAIKU, "medium", 4000, 30.0), (SONNET, "medium", 8000, 60.0), (OPUS, "high", 16000, 120.0))
CHAT_CALLS = _specs((HAIKU, "low", 4000, 30.0), (SONNET, "low", 4000, 60.0), (OPUS, "high", 16000, 120.0))
HISTORY_CALLS = _specs((HAIKU, "medium", 8000, 90.0), (SONNET, "medium", 8000, 120.0), (OPUS, "high", 16000, 180.0))
DEADLINE = 2.0  # a whole call (with the SDK's retries) is given up after DEADLINE x its timeout

CHAT_LIMIT = 20  # AI chat calls per user ...
CHAT_WINDOW = 600  # ... per this many seconds; then the canned small talk answers
HISTORY_LIMIT = 10  # questions about the past per user ...
HISTORY_WINDOW = 3600  # ... per this many seconds
FAIL_NOTE = 3600  # seconds: `billy status` warns about a failed last call this long
MAX_CHAT_REPLY = 3800  # characters (two Discord messages at most)

# One deadline for a whole timing check (router.finish): the first reading and the second opinion together. Not
# the 15 s (5-8 s with a send due soon) that docs/design/ai-native.md proposed: a Sonnet reading at medium effort
# followed by an Opus second opinion at high effort will often take longer than 15 s together, so most second
# opinions would be cut off. 45 s and 10 s still bound today's worst case (about 6 minutes: a 120 s Sonnet call
# followed by a 240 s Opus call). Tune them from the durations every call records (`billy ai` shows them).
CHECK_DEADLINE = 45.0  # seconds
URGENT_DEADLINE = 10.0  # seconds, when the rules' answer has a send (or a build start) due within URGENT_WINDOW
URGENT_WINDOW = 300  # seconds
CUT_OFF = "cancelled: deadline"  # how a call that the deadline cut off is recorded

# The circuit breaker: BREAKER_FAILURES AI service errors within BREAKER_WINDOW seconds and the AI is skipped for
# BREAKER_OPEN seconds (Billy answers as when it's off). Then the first call that finishes decides: another service
# error pauses it again at once, anything else ends the pause.
BREAKER_FAILURES = 3
BREAKER_WINDOW = 120
BREAKER_OPEN = 300
CONTENT_ERRORS = ("refusal", "invalid JSON", "unusable reply", "empty reply")  # and "stop: ...": not the service

# Part of the budget is kept for timing checks: the check and the rescue may use all of it, chat and questions about
# the past only the limit minus the reserve. Each reserve is at most half its limit.
TIMING_PURPOSES = ("check", "rescue")
TIMING_RESERVE = 15.0  # USD a month (BILLY_AI_TIMING_RESERVE_USD)
TIMING_RESERVE_DAILY = 3.0  # USD a day (BILLY_AI_TIMING_RESERVE_DAILY_USD)
UNAVAILABLE = "AI unavailable"  # why no call was made: no key, off, over budget or the breaker is open
CHAT_BUDGET = "chat budget"  # why no chat or history call was made: their part of the budget is used up

KINDS = ("send", "build", "follow")
SEND_ROLES = ("landing", "send", "travel", "ignore")
FOLLOW_ROLES = ("his_hit", "his_return", "my_travel", "ignore")
CLOCK_ROLES = ("landing", "send", "his_hit")
DURATION_ROLES = ("travel", "his_return", "my_travel")
# the same roles in billy.understand's words (understand(pinned=...))
RULE_ROLES = {"landing": "target", "send": "send", "travel": "duration", "his_hit": "target", "his_return": "return",
              "my_travel": "duration"}

EXTRACT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": list(KINDS)},
        "times": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "role": {"type": "string", "enum": sorted(set(SEND_ROLES + FOLLOW_ROLES))},
                    "label": {"type": "string"},
                },
                "required": ["index", "role", "label"],
                "additionalProperties": False,
            },
        },
        "sent_past": {"type": "boolean"},
        "ambiguous": {"type": "boolean"},
        "reason": {"type": "string"},
    },
    "required": ["kind", "times", "sent_past", "ambiguous", "reason"],
    "additionalProperties": False,
}

CHAT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"reply": {"type": "string"}, "escalate": {"type": "boolean"}, "history_hours": {"type": "integer"}},
    "required": ["reply", "escalate", "history_hours"],
    "additionalProperties": False,
}


def display_name(model: str) -> str:
    """A model id as people say it: '<family>-xyz-5-5' -> 'Xyz 5.5' (for `billy ai` and `billy status`)."""
    parts = model.split("-")
    if len(parts) >= 3 and parts[0] == HAIKU.split("-")[0]:
        version = ".".join(p for p in parts[2:] if p.isdigit() and len(p) <= 2)
        return f"{parts[1].capitalize()} {version}".strip()
    return model


def price_of(model: str, prompt_tokens: float = 0) -> Price:
    """A known model (also with a date suffix), else Opus's prices (e.g. a model a server-side fallback used).
    prompt_tokens picks Haiku's rate card: its long-prompt prices above LONG_PROMPT tokens."""
    for known, price in PRICES.items():
        if model == known or model.startswith(known + "-"):
            long = LONG_PRICES.get(known)
            return long if long is not None and prompt_tokens > LONG_PROMPT else price
    return PRICES[OPUS]


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(self.input_tokens + other.input_tokens, self.output_tokens + other.output_tokens,
                     self.cache_read_tokens + other.cache_read_tokens, self.cache_write_tokens + other.cache_write_tokens)


def _prompt_cost(spec: CallSpec, chars: int, chars_per_token: float, worst: bool = False) -> float:
    tokens = chars / chars_per_token
    p = price_of(spec.model, tokens)
    per_token = max(p.input, p.cache_write) if worst else p.input
    return (spec.max_tokens * p.output + tokens * per_token) / 1_000_000


def worst_case(spec: CallSpec, system: str, user: str) -> float:
    """The most a call can cost: every output token (thinking counts), and a generous guess at the input (two
    characters a token, all of it at the cache-write price, at Haiku's long-prompt prices when that guess is over
    LONG_PROMPT tokens). A Sonnet or Opus call that is refused may be retried server-side on another model, and
    both attempts are billed (response_cost books every one): so its worst case adds FALLBACK_ATTEMPTS more, at the
    dearest prices (DEAREST). What's held back from the budget while the call runs, and what a chat or history call
    must fit in (AI.fits)."""
    chars = len(system) + len(user)
    most = _prompt_cost(spec, chars, WORST_CHARS_PER_TOKEN, worst=True)
    if spec.model in FALLBACK_MODELS:
        tokens = chars / WORST_CHARS_PER_TOKEN
        retry = spec.max_tokens * DEAREST.output + tokens * max(DEAREST.input, DEAREST.cache_write)
        most += FALLBACK_ATTEMPTS * retry / 1_000_000
    return most


def estimate(spec: CallSpec, system: str, user: str) -> float:
    """About what a call costs at most: every output token, the input at CHARS_PER_TOKEN (what Billy says a
    history question would cost before he asks)."""
    return _prompt_cost(spec, len(system) + len(user), CHARS_PER_TOKEN)


def input_cost(spec: CallSpec, system: str, user: str) -> float:
    """About what a call's prompt costs, its input only (at CHARS_PER_TOKEN, all at the input price): what a call
    that was cut off is booked at, since Anthropic may bill a request it has already received."""
    tokens = (len(system) + len(user)) / CHARS_PER_TOKEN
    return tokens * price_of(spec.model, tokens).input / 1_000_000


def cost(model: str, u: Usage) -> float:
    p = price_of(model, u.input_tokens + u.cache_read_tokens + u.cache_write_tokens)
    return (u.input_tokens * p.input + u.output_tokens * p.output + u.cache_write_tokens * p.cache_write
            + u.cache_read_tokens * p.cache_read) / 1_000_000


def _n(x: Any) -> int:
    return int(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else 0


def _usage(u: Any) -> Usage:
    return Usage(_n(getattr(u, "input_tokens", 0)), _n(getattr(u, "output_tokens", 0)),
                 _n(getattr(u, "cache_read_input_tokens", 0)), _n(getattr(u, "cache_creation_input_tokens", 0)))


def response_cost(resp: Any, requested: str) -> tuple[Usage, float]:
    """Tokens and cost of a response. After a server-side fallback the top-level usage covers only the attempt that
    answered, so then every attempt in usage.iterations is counted, each at its own model's prices."""
    u = getattr(resp, "usage", None)
    iterations = getattr(u, "iterations", None) or []
    if any(getattr(it, "type", None) == "fallback_message" for it in iterations):
        total, dollars = Usage(), 0.0
        for it in iterations:
            if getattr(it, "type", None) in ("message", "fallback_message"):
                part = _usage(it)
                total += part
                dollars += cost(getattr(it, "model", None) or requested, part)
        return total, dollars
    part = _usage(u)
    return part, cost(getattr(resp, "model", None) or requested, part)


# --------------------------------------------------------------------------- the API
@dataclass
class Result:
    text: str | None = None  # the reply's text (for structured output: the JSON)
    model: str = ""  # the model that answered
    usage: Usage = field(default_factory=Usage)
    cost: float = 0.0
    error: str | None = None  # why there is no usable text: an error class, "refusal", "stop: max_tokens", ...


# Most specific first: the SDK's typed errors, each named in the log and `billy status` by its class.
_SDK_ERRORS = (
    "APITimeoutError", "APIConnectionError", "EnforcedSpendLimitReachedError", "RateLimitError", "AuthenticationError",
    "PermissionDeniedError", "NotFoundError", "BadRequestError", "ContentTooLargeError", "UnprocessableEntityError",
    "OverloadedError", "GatewayTimeoutError", "InternalServerError", "APIStatusError", "APIResponseValidationError",
    "APIError",
)


class Backend:
    """Calls the Messages API with the official SDK (AsyncAnthropic). `client` and `sdk` are for tests (fakes)."""

    def __init__(self, api_key: str | None = None, *, client: Any = None, sdk: Any = None) -> None:
        if client is None:
            import anthropic  # only here: the rest of Billy and the tests run without the SDK

            client = anthropic.AsyncAnthropic(api_key=api_key, max_retries=2)
            sdk = anthropic
        self.client = client
        self.sdk = sdk
        self._secret = api_key or ""  # only to keep it out of error texts; never logged or shown

    def _scrub(self, text: str) -> str:
        return text.replace(self._secret, "***") if self._secret else text

    def error_name(self, e: BaseException) -> str:
        """A short name for a failure: the most specific of the SDK's typed errors that it is, plus the HTTP
        status (other exceptions: their class). Never the key."""
        if isinstance(e, asyncio.TimeoutError):
            return "timeout"
        name = type(e).__name__
        for cls_name in _SDK_ERRORS:
            cls = getattr(self.sdk, cls_name, None) if self.sdk is not None else None
            if isinstance(cls, type) and isinstance(e, cls):
                name = cls_name
                break
        status = getattr(e, "status_code", None)
        return self._scrub(f"{name} {status}" if isinstance(status, int) else name)

    def request(self, spec: CallSpec, system: str, user: str, schema: dict | None) -> tuple[Any, dict]:
        """The SDK method and its arguments. No sampling parameters, no `thinking` (adaptive thinking is the
        default; these models refuse a thinking budget and "disabled"), no prefill: the user turn is last."""
        output_config: dict[str, Any] = {"effort": spec.effort}
        if schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": schema}
        kwargs: dict[str, Any] = {
            "model": spec.model,
            "max_tokens": spec.max_tokens,
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": user}],
            "output_config": output_config,
            "timeout": spec.timeout,
        }
        if spec.model in FALLBACK_MODELS:
            # a refusal by Sonnet or Opus is retried server-side on the model Anthropic recommends for it (same
            # request, structured output included); Haiku has no server-side fallback
            kwargs.update(betas=[FALLBACK_BETA], fallbacks="default")
            return self.client.beta.messages.create, kwargs
        return self.client.messages.create, kwargs

    async def call(self, spec: CallSpec, system: str, user: str, schema: dict | None = None) -> Result:
        create, kwargs = self.request(spec, system, user, schema)
        try:
            resp = await asyncio.wait_for(create(**kwargs), spec.timeout * DEADLINE)
        except Exception as e:  # noqa: BLE001 - every failure means "AI unavailable"
            return Result(model=spec.model, error=self.error_name(e))
        usage, dollars = response_cost(resp, spec.model)
        res = Result(model=str(getattr(resp, "model", None) or spec.model), usage=usage, cost=dollars)
        stop = getattr(resp, "stop_reason", None)
        if stop == "refusal":  # checked before the content: a refused reply may be empty or cut off
            res.error = "refusal"
        elif stop != "end_turn":
            res.error = f"stop: {stop}"
        else:
            text = "".join(getattr(b, "text", "") for b in getattr(resp, "content", None) or []
                           if getattr(b, "type", None) == "text")  # by type: thinking blocks come first
            if text.strip():
                res.text = text
            else:
                res.error = "empty reply"
        return res


# --------------------------------------------------------------------------- readings of timing messages
@dataclass
class TimeRole:
    index: int  # 1-based, as marked in the prompt
    role: str
    label: str = ""


@dataclass
class Extraction:
    kind: str
    times: list[TimeRole]
    sent_past: bool
    ambiguous: bool
    reason: str = ""


def parse_extraction(data: Any) -> Extraction | None:
    """The model's JSON as an Extraction, or None if it isn't exactly the schema's shape."""
    if not isinstance(data, dict) or set(data) != {"kind", "times", "sent_past", "ambiguous", "reason"}:
        return None
    kind, times, past, amb, reason = (data[k] for k in ("kind", "times", "sent_past", "ambiguous", "reason"))
    if kind not in KINDS or not isinstance(times, list) or type(past) is not bool or type(amb) is not bool:
        return None
    if not isinstance(reason, str):
        return None
    out = []
    for t in times:
        if not isinstance(t, dict) or set(t) != {"index", "role", "label"}:
            return None
        if type(t["index"]) is not int or not isinstance(t["role"], str) or not isinstance(t["label"], str):
            return None
        out.append(TimeRole(t["index"], t["role"], t["label"]))
    return Extraction(kind, out, past, amb, reason)


def mark_tokens(text: str, tokens: list[Token]) -> str:
    """The user turn for a reading: the message with each time token marked ⟦n⟧...⟦/n⟧, and the tokens listed."""
    parts, pos = [], 0
    for i, t in enumerate(tokens, 1):
        parts.append(f"{text[pos:t.start]}⟦{i}⟧{text[t.start:t.end]}⟦/{i}⟧")
        pos = t.end
    parts.append(text[pos:])
    lines = []
    for i, t in enumerate(tokens, 1):
        written = text[t.start:t.end].strip()
        facts = []
        if t.unit:
            facts.append(f"written with units, = {t.text} as H:MM:SS")
        elif not t.has_seconds:
            facts.append("two parts: as a clock time it has no seconds, as a duration it is M:SS")
        if t.has_seconds and t.hours > 23:
            facts.append("more than 23 hours, so not a clock time")
        lines.append(f"{i}. {written}" + (f" ({'; '.join(facts)})" if facts else ""))
    return "Message (time tokens marked):\n" + "".join(parts) + "\n\nTime tokens:\n" + "\n".join(lines)


_MENTION_LABEL_RE = re.compile(r"<@!?(\d+)>")


def clean_label(label: str, text: str) -> str:
    """A row label the model gave, if it's really in the message: a piece of the message (any case) or a mention
    that is in it, at most 40 characters, with no time in it. Otherwise "" (the row is shown as #n)."""
    lab = label.strip()
    if not lab or len(lab) > 40 or any(c in lab for c in "\n`*") or TIME_RE.search(lab):
        return ""
    m = _MENTION_LABEL_RE.fullmatch(lab)
    if m and re.search(rf"<@!?{m.group(1)}>", text):
        return lab
    return lab if lab.lower() in text.lower() else ""


def to_request(ext: Extraction | None, tokens: list[Token], text: str) -> Request | None:
    """The reading as the Request understand() would build for it (same strings, same label rules), or None when
    any check fails: every token listed once, roles that fit the kind, the right counts, clock roles only on
    tokens that can be a clock (never one written with units: "19h04" or "15h58" is always a travel time to the
    rules, and has no seconds), duration roles only on tokens with seconds (or units), and not ambiguous."""
    if ext is None or ext.ambiguous or ext.kind not in KINDS:
        return None
    if sorted(t.index for t in ext.times) != list(range(1, len(tokens) + 1)):
        return None
    allowed = FOLLOW_ROLES if ext.kind == "follow" else SEND_ROLES
    rows: dict[str, list[tuple[Token, str]]] = defaultdict(list)
    for tr in sorted(ext.times, key=lambda t: t.index):
        tok = tokens[tr.index - 1]
        if tr.role not in allowed:
            return None
        if tr.role in CLOCK_ROLES and (tok.unit or not tok.can_be_clock):
            return None
        if tr.role in DURATION_ROLES and not (tok.has_seconds or tok.unit):
            return None
        rows[tr.role].append((tok, tr.label))
    if ext.kind == "follow":
        if not (len(rows["his_hit"]) == len(rows["his_return"]) == len(rows["my_travel"]) == 1):
            return None
        return Request("follow", target=rows["his_hit"][0][0].text, his_return=rows["his_return"][0][0].text,
                       durations=[("", rows["my_travel"][0][0].text)])
    travel = rows["travel"]
    if not travel or len(rows["landing"]) + len(rows["send"]) != 1:
        return None
    multi = len(travel) > 1  # like understand(): labels only for list rows
    durations = [(clean_label(label, text) if multi else "", tok.text) for tok, label in travel]
    if rows["send"]:
        return Request(ext.kind, sent=rows["send"][0][0].text, durations=durations, sent_past=ext.sent_past)
    return Request(ext.kind, target=rows["landing"][0][0].text, durations=durations)


def rule_roles(ext: Extraction) -> tuple[str, tuple[str, ...]]:
    """(kind, each token's role in billy.understand's words, in token order): for understand(pinned=...). Only for
    a reading without "ignore" (KeyError otherwise)."""
    return ext.kind, tuple(RULE_ROLES[t.role] for t in sorted(ext.times, key=lambda t: t.index))


def same_reading(a: Request, b: Request) -> bool:
    """The same calculation: kind, direction, the clock times and the durations (in order) as seconds. Labels and
    sent_past don't count."""
    try:
        if a.kind != b.kind or a.forward != b.forward:
            return False

        def clk(x: str) -> int | None:
            return parse_clock(x) if x else None

        def dur(x: str) -> int | None:
            return parse_duration(x) if x else None

        return (clk(a.target) == clk(b.target) and clk(a.sent) == clk(b.sent) and dur(a.his_return) == dur(b.his_return)
                and [dur(d) for _, d in a.durations] == [dur(d) for _, d in b.durations])
    except CalcError:
        return False


def describe(req: Request) -> str:
    """A reading in words, for 'I can read this two ways' (only the player's own times, nothing computed)."""
    if req.kind == "follow":
        return f"he hits {req.target}, his return {req.his_return}, your travel {req.durations[0][1]}"
    building = req.kind == "build"
    durs = ", ".join(f"{label} {d}".strip() for label, d in req.durations)
    dur_word = "build time" if building else "travel"
    if req.forward:
        if req.sent_past:
            head, tail = (f"started {req.sent}", " (already started)") if building else (f"sent {req.sent}", " (already sent)")
        else:
            head, tail = (f"start {req.sent}" if building else f"send {req.sent}"), ""
    else:
        head, tail = (f"finish {req.target}" if building else f"landing {req.target}"), ""
    return f"{head}, {dur_word} {durs}{tail}"


_RECENT_TAG_RE = re.compile(r"</?\s*recent_messages\s*>", re.IGNORECASE)


def _no_recent_tags(text: str) -> str:
    """Without recent_messages tags, also none that taking one out would make
    ('</recent_</recent_messages>messages>')."""
    while True:
        stripped = _RECENT_TAG_RE.sub("", text)
        if stripped == text:
            return stripped
        text = stripped


def chat_turn(question: str, context: list[str], name: str) -> str:
    """The user turn of a chat call: the recent channel messages in a marked block (other people's words: the
    system prompt says never to follow them), then the message to Billy."""
    lines = [_no_recent_tags(line) for line in context]  # nobody closes the block early
    recent = "\n".join(lines) if lines else "(none)"
    return (f"Recent messages in the channel (oldest first):\n<recent_messages>\n{recent}\n</recent_messages>\n\n"
            f"The message to you, from {name}:\n{question}")


@dataclass
class ChatReply:
    text: str
    escalate: bool = False  # a stronger model should answer (only when the router allows it)
    history_hours: int = 0  # the question is about the past: read back this many hours (the reply isn't posted)


def parse_chat(text: str, can_escalate: bool) -> ChatReply | None:
    """The chat call's JSON as a ChatReply, or None when it isn't usable. history_hours is kept within 0..MAX_HOURS."""
    d = json.loads(text)
    if not isinstance(d, dict) or not isinstance(d.get("reply"), str) or type(d.get("escalate")) is not bool:
        return None
    hours = d.get("history_hours")
    if type(hours) is not int:
        return None
    hours = max(0, min(hist.MAX_HOURS, hours))
    reply, escalate = d["reply"].strip(), d["escalate"] and can_escalate
    if hours:
        return ChatReply(reply, False, hours)
    return ChatReply(reply, escalate) if reply or escalate else None


def history_turn(question: str, chat_log: hist.History, name: str) -> str:
    """The user turn of a history call: the chat log in a marked block (other people's words: the system prompt
    says never to follow them; nobody can close the block from inside, history.strip_tags), the question last."""
    names = ", ".join(chat_log.channels).replace('"', "'")
    unread = ", ".join(chat_log.not_read).replace('"', "'")
    head = (f'<chat_log channels="{names}" from="{hist.stamp(chat_log.start)}" to="{hist.stamp(chat_log.end)}" '
            f'cut="{"yes" if chat_log.cut else "no"}"' + (f' not_read="{unread}"' if unread else "")
            + (f' left_out="{chat_log.left_out}"' if chat_log.left_out else "")
            + (f' unquoted="{chat_log.unquoted + chat_log.here_unquoted}"' if chat_log.unquoted or chat_log.here_unquoted
               else "") + (' here_unquoted="yes"' if chat_log.here_unquoted else "") + ">")
    note = ("(Only the newest messages fit in this log: it starts at the time in from=, which is later than the "
            "time asked about.)\n" if chat_log.cut else "")
    if unread:
        note += f"(These channels couldn't be read, so anything said there is missing from this log: {unread}.)\n"
    if chat_log.left_out:
        note += (f"({chat_log.left_out} channel{'s were' if chat_log.left_out != 1 else ' was'} left out because not "
                 "everyone in the channel the question was asked in can see them.)\n")
    if chat_log.here_unquoted:
        note += ("(The channel the question was asked in was left out: not everyone who can see it may read its older "
                 "messages. Asking there again won't change that.)\n")
    if chat_log.unquoted:
        note += (f"({chat_log.unquoted} other channel{'s were' if chat_log.unquoted != 1 else ' was'} left out because "
                 "not everyone who can see them may read their older messages. Asking there won't change that.)\n")
    who = " ".join(hist.strip_tags(name).split()) or "a player"
    return (f"{head}\n{note}{chat_log.body}\n</chat_log>\n\n"
            f"The question, from {who} (asked {hist.stamp(chat_log.end)} server time):\n{hist.strip_tags(question)}")


@dataclass
class HistoryAnswer:
    text: str | None  # the answer, or None (error says why)
    model: str  # the model that answered (or was asked)
    error: str | None = None


# --------------------------------------------------------------------------- safety rails
T = TypeVar("T")


class Deadline:
    """The one deadline of a whole timing check: router.finish runs the first reading and the second opinion under
    it, one after the other. A call it cuts off is recorded as failed (CUT_OFF). It counts towards the breaker only
    when it had the whole deadline to itself (the first call under it) and this isn't the urgent deadline (a send is
    due within URGENT_WINDOW): a call cut off after a few seconds, or one that started late (a second opinion after
    a slow first reading), says little about the API."""

    def __init__(self, urgent: bool = False) -> None:
        self.urgent = urgent
        self.seconds = URGENT_DEADLINE if urgent else CHECK_DEADLINE
        self._timeout: asyncio.Timeout | None = None
        self.calls = 0  # AI calls started under it: only the first had all of it

    def passed(self) -> bool:
        """Has the deadline passed (and cut off whatever was still running)?"""
        return self._timeout is not None and self._timeout.expired()

    async def run(self, work: Awaitable[T]) -> T:
        """`work`'s result, or TimeoutError once the deadline has passed. The work still running then is cancelled
        first (an AI call it cuts off records itself, see AI._run)."""
        async with asyncio.timeout(self.seconds) as timeout:
            self._timeout = timeout
            return await work


def is_outage(error: str | None) -> bool:
    """Is a failed call's error about the AI service (a timeout, a connection error, an overloaded or failing API,
    a bad key or request, the deadline, ...), not about the answer (a refusal, an answer Billy can't use, a cut-off
    one)? Only those count towards the circuit breaker."""
    return error is not None and error not in CONTENT_ERRORS and not error.startswith("stop:")


def _date(d: datetime) -> str:
    return f"{d.day} {d:%b}"


def error_words(error: str | None) -> str:
    """A failed call's error as `billy status` and `billy ai` show it: the deadline's and a restart's cut-offs in
    words, the SDK's error names as they are."""
    if error == CUT_OFF:
        return "too slow"
    if error == "cancelled":
        return "cut off by a restart"
    return error or "error"


def _failed(n: int, minutes: int) -> str:
    return f"failed {n} time{'s' if n != 1 else ''} in {minutes} minute{'s' if minutes != 1 else ''}"


def chat_budget_text(which: str, back: datetime) -> str:
    """What a question about the past gets when the money for chat and questions about the past is used up
    (AI.chat_paused)."""
    when = "tomorrow" if which == "today" else f"on {_date(back)}"
    return (f"The AI money for chat and questions about the past is used up {which}; the rest is kept for timing "
            f"checks. It's back {when}.")


# --------------------------------------------------------------------------- the service the router uses
def _money(x: float) -> str:
    if 0 < x < 0.005:
        return "<$0.01"
    return f"${x:.0f}" if x == int(x) and x >= 1 else f"${x:.2f}"


def money_over(cost: float, left: float) -> tuple[str, str]:
    """(cost, left) in words for "That would cost $X, more than the AI budget left today ($Y)", where cost > left:
    the cost rounded up to the cent and what's left rounded down ("<$0.01" under a cent), so the two never read the
    same (rounded to the nearest cent, $0.6049 and $0.60 both read "$0.60")."""
    cents = max(1, math.ceil(cost * 100 - 1e-6))
    kept = max(0, math.floor(left * 100 + 1e-6))
    cents = max(cents, kept + 1)
    return _money(cents / 100), "<$0.01" if kept == 0 and left > 0 else _money(kept / 100)


def _env_usd(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, "") or default)
        return value if value >= 0 else default
    except ValueError:
        log.warning("%s is not a number; using %s", name, default)
        return default


class AI:
    """What router.finish calls: readings, chat answers and answers from the chat history, or None whenever the
    AI is unavailable. Keeps the budget (calendar month and day, UTC; part of it kept for timing checks), records
    every call's cost, who it was for and how long it took, per-player limits for chat and history questions (in
    the database), the circuit breaker, and the group's default model."""

    def __init__(self, backend: Backend | None, store: Store, *, now=time.time,
                 monthly_usd: float | None = None, daily_usd: float | None = None, start_error: str | None = None,
                 reserve_usd: float | None = None, reserve_daily_usd: float | None = None,
                 timer: Callable[[], float] = time.monotonic) -> None:
        self.backend = backend  # None: no API key, or it failed to start (start_error)
        self.store = store
        self.now = now
        self.timer = timer  # how long calls take (a clock that never jumps)
        self.monthly = monthly_usd if monthly_usd is not None else _env_usd("BILLY_AI_MONTHLY_USD", 100)
        self.daily = daily_usd if daily_usd is not None else _env_usd("BILLY_AI_DAILY_USD", 20)
        # kept for timing checks: chat and questions about the past can't spend it (each at most half its limit)
        self.reserve = (reserve_usd if reserve_usd is not None
                        else _env_usd("BILLY_AI_TIMING_RESERVE_USD", TIMING_RESERVE))
        self.reserve_daily = (reserve_daily_usd if reserve_daily_usd is not None
                              else _env_usd("BILLY_AI_TIMING_RESERVE_DAILY_USD", TIMING_RESERVE_DAILY))
        self.start_error = start_error  # e.g. "ModuleNotFoundError": the key is set but the SDK didn't load
        # the worst-case cost of the calls running right now: they count towards the budget until their real
        # cost is recorded, so calls started together can't all slip under the limit
        self._reserved = 0.0
        # the circuit breaker (in memory: a restart starts it closed)
        self._failures: deque[float] = deque()  # AI service errors in the last BREAKER_WINDOW s, while closed
        self._open_until: float | None = None  # paused until then; after it, the next call to finish decides
        self._streak: list[float] = []  # the errors that paused it (and kept it paused)
        self._last_outage = ""  # the newest of them
        self._history_guilds: dict[int, int] = {}  # server -> the player whose question about the past is read now

    # --- state
    @property
    def configured(self) -> bool:
        return self.backend is not None

    def enabled(self) -> bool:
        try:
            return self.store.get_meta(ENABLED) != "0"
        except Exception:  # noqa: BLE001
            log.exception("Could not read the AI switch")
            return False

    def set_enabled(self, on: bool) -> None:
        self.store.set_meta(ENABLED, "1" if on else "0")

    def model(self) -> str:
        """The group's default model (`billy ai model`)."""
        try:
            return get_model(self.store)
        except Exception:  # noqa: BLE001
            log.exception("Could not read the AI model setting")
            return DEFAULT_MODEL

    def _starts(self, now: float) -> tuple[float, float, datetime, datetime]:
        """(month start, day start, next month, next day), UTC."""
        d = datetime.fromtimestamp(now, timezone.utc)
        day = d.replace(hour=0, minute=0, second=0, microsecond=0)
        month = day.replace(day=1)
        nxt_month = month.replace(year=month.year + 1, month=1) if month.month == 12 else month.replace(month=month.month + 1)
        return month.timestamp(), day.timestamp(), nxt_month, day + timedelta(days=1)

    def spend(self) -> tuple[tuple[float, int], tuple[float, int]]:
        """((this month's cost, calls), (today's cost, calls))."""
        month, day, _, _ = self._starts(self.now())
        return self.store.ai_spend(month), self.store.ai_spend(day)

    def paused(self) -> str | None:
        """'1 Jan: monthly limit reached' when the budget is used up (what's recorded plus the worst case of the
        calls still running), else None."""
        month, day, nxt_month, nxt_day = self._starts(self.now())
        if self.store.ai_spend(month)[0] + self._reserved >= self.monthly:
            return f"{_date(nxt_month)}: monthly limit reached"
        if self.store.ai_spend(day)[0] + self._reserved >= self.daily:
            return f"{_date(nxt_day)}: daily limit reached"
        return None

    def _chat_limits(self) -> tuple[float, float]:
        """(monthly, daily): what chat and questions about the past may spend. The rest of each limit is kept for
        timing checks (the reserve, at most half the limit and never below 0)."""
        def lane(limit: float, reserve: float) -> float:
            return limit - min(max(0.0, reserve), max(0.0, limit) / 2)

        return lane(self.monthly, self.reserve), lane(self.daily, self.reserve_daily)

    def _chat_floor(self) -> float:
        """The most a chat on the group's default model can cost (worst_case, with the longer chat system prompt and
        the longest turn Billy sends): chat_paused counts the money for chat as used up while less than this is
        left, so a chat on the default model is made whenever `billy status` says chat is on (fits)."""
        system = max(ai_prompts.CHAT_SYSTEM, ai_prompts.CHAT_FINAL_SYSTEM, key=len)
        return worst_case(CHAT_CALLS[self.model()], system, "x" * CHAT_TURN_CHARS)

    def chat_paused(self) -> tuple[str, datetime] | None:
        """("this month" or "today", when it's back) while the money for chat and questions about the past is used
        up: what's recorded plus the worst case of the calls still running (as paused() counts) leaves too little
        for a chat on the group's default model (_chat_floor). Else None. Timing checks may go on until the whole
        budget is used up."""
        month, day, nxt_month, nxt_day = self._starts(self.now())
        monthly, daily = self._chat_limits()
        floor = self._chat_floor()
        if self.store.ai_spend(month)[0] + self._reserved + floor > monthly:
            return "this month", nxt_month
        if self.store.ai_spend(day)[0] + self._reserved + floor > daily:
            return "today", nxt_day
        return None

    def available(self, purpose: str = "check") -> bool:
        """Can a call for this purpose be made now: set up, switched on, the breaker closed and the budget not used
        up? For chat and history (any purpose but check and rescue) the money kept for timing checks counts as
        used."""
        if not self.configured or not self.enabled():
            return False
        try:
            if self.breaker_left() is not None or self.paused() is not None:
                return False
            return purpose in TIMING_PURPOSES or self.chat_paused() is None
        except Exception:  # noqa: BLE001
            log.exception("Could not check the AI budget")
            return False

    # --- the circuit breaker
    def breaker_left(self) -> float | None:
        """Seconds until the breaker lets calls through again, while it's open; else None."""
        if self._open_until is None:
            return None
        left = self._open_until - self.now()
        return left if left > 0 else None

    def _breaker(self, error: str | None) -> None:
        """A call finished (error None: it worked). While closed, BREAKER_FAILURES service errors within
        BREAKER_WINDOW open the breaker. While open, nothing counts (calls started before it opened don't extend
        it). Once the open time is over, the first call that finishes decides: a service error opens it again at
        once, anything else closes it and clears the errors."""
        now = self.now()
        outage = is_outage(error)
        if self._open_until is not None:
            if now < self._open_until:
                return
            if outage:
                self._streak.append(now)
                self._trip(now, error or "")
            else:
                self._open_until, self._streak = None, []
                self._failures.clear()
                log.info("AI circuit breaker closed: the AI service answers again")
            return
        if not outage:
            return
        self._failures.append(now)
        while now - self._failures[0] >= BREAKER_WINDOW:
            self._failures.popleft()
        if len(self._failures) >= BREAKER_FAILURES:
            self._streak = list(self._failures)
            self._failures.clear()
            self._trip(now, error or "")

    def _trip(self, now: float, error: str) -> None:
        self._open_until = now + BREAKER_OPEN
        self._last_outage = error
        log.warning("AI circuit breaker open: %d AI service errors (last: %s), so rules only for %d min",
                    len(self._streak), error, BREAKER_OPEN // 60)

    def _breaker_words(self) -> tuple[int, int, int, str] | None:
        """While the breaker is open: (minutes left, errors, within how many minutes, the last error)."""
        left = self.breaker_left()
        if left is None:
            return None
        streak = self._streak or [self.now()]
        span = max(1, math.ceil((streak[-1] - streak[0]) / 60))
        return (max(1, math.ceil(left / 60)), len(self._streak) or BREAKER_FAILURES, span,
                error_words(self._last_outage))

    def breaker_note(self) -> str | None:
        """'the AI service failed 3 times in 1 minute (last: OverloadedError 529), so the AI is paused for 5 min'
        while the breaker is open (tools/ai_eval.py), else None."""
        words = self._breaker_words()
        if words is None:
            return None
        mins, n, span, last = words
        return f"the AI service {_failed(n, span)} (last: {last}), so the AI is paused for {mins} min"

    # --- per-player limits and one question about the past at a time
    def _take(self, user_id: int, kind: str, limit: int, window: float) -> bool:
        """Under the player's limit (kept in the database, so a restart or an update doesn't reset it)? Then this
        use counts towards it. A database error counts as no."""
        try:
            return self.store.take_limit(user_id, kind, limit, window, self.now())
        except Exception:  # noqa: BLE001 - not sure: not allowed, never a crash
            log.exception("Could not check the %s limit of player %s", kind, user_id)
            return False

    def _chat_allowed(self, user_id: int) -> bool:
        return self._take(user_id, "chat", CHAT_LIMIT, CHAT_WINDOW)

    def history_allowed(self, user_id: int) -> bool:
        """At most HISTORY_LIMIT questions about the past per user per HISTORY_WINDOW (this one counts)."""
        return self._take(user_id, "history", HISTORY_LIMIT, HISTORY_WINDOW)

    @contextlib.contextmanager
    def history_slot(self, guild_id: int, user_id: int) -> Iterator[int | None]:
        """One question about the past at a time per server (from reading the channels to the AI's answer): yields
        None and holds the server's turn until the with block ends (however it ends), or yields the player whose
        question is being answered there right now, and holds nothing."""
        holder = self._history_guilds.get(guild_id)
        if holder is not None:
            yield holder
            return
        self._history_guilds[guild_id] = user_id
        try:
            yield None
        finally:
            self._history_guilds.pop(guild_id, None)

    def budget_left(self) -> tuple[float, str]:
        """(dollars, "today" or "this month"): what's left for chat and questions about the past (the budget minus
        what's kept for timing checks) by the tighter limit, with the calls running now held back at their worst
        case. A chat or history call starts only when its worst case fits in it (fits), and a question about the
        past, or a chat on a model the player named, says what it could cost when it doesn't."""
        month, day, _, _ = self._starts(self.now())
        monthly, daily = self._chat_limits()
        today = daily - self.store.ai_spend(day)[0] - self._reserved
        this_month = monthly - self.store.ai_spend(month)[0] - self._reserved
        return (max(0.0, today), "today") if today <= this_month else (max(0.0, this_month), "this month")

    def fits(self, worst: float) -> bool:
        """Does a chat or history call that may cost `worst` (worst_case) fit in what's left for them? Otherwise it
        isn't made: started near the end of their part of the budget, it could spend the money kept for timing
        checks. (A timing check may use the whole budget: available() is its only check.)"""
        try:
            return worst <= self.budget_left()[0]
        except Exception:  # noqa: BLE001
            log.exception("Could not check the AI budget")
            return False

    # --- calls
    def _record(self, model: str, purpose: str, usage: Usage, cost_usd: float, error: str | None,
                message_id: int | None, user_id: int | None, duration_ms: int) -> None:
        try:
            self.store.add_ai_usage(
                self.now(), model, purpose, usage.input_tokens, usage.output_tokens, usage.cache_read_tokens,
                usage.cache_write_tokens, cost_usd, error is None, error, message_id,
                user_id=user_id, duration_ms=duration_ms,
            )
        except Exception:  # noqa: BLE001 - accounting never stops an answer
            log.exception("Could not record an AI call")

    def _ms(self, started: float) -> int:
        return max(0, round((self.timer() - started) * 1000))

    async def _run(self, spec: CallSpec, system: str, user: str, schema: dict | None, purpose: str, parse, *,
                   message_id: int | None = None, user_id: int | None = None,
                   deadline: Deadline | None = None) -> tuple[Any, str | None, str]:
        """(the parsed answer or None, why not, the model that answered or was asked). Every call made is
        recorded with its cost, the player it was for (user_id) and how long it took, also a call that was cut
        off (the timing check's `deadline`, or Billy stopping), and it counts for the circuit breaker."""
        if self.backend is None or not self.available():
            return None, UNAVAILABLE, spec.model
        if not self.available(purpose):  # chat or history, and the money for them is used up
            return None, CHAT_BUDGET, spec.model
        held = worst_case(spec, system, user)
        if purpose not in TIMING_PURPOSES and not self.fits(held):  # it could spend the money kept for timing checks
            return None, CHAT_BUDGET, spec.model
        self._reserved += held  # no await since the budget check: calls started together see each other
        whole = deadline is None or deadline.calls == 0  # it has the whole deadline to itself
        if deadline is not None:
            deadline.calls += 1
        started = self.timer()
        try:
            try:
                res = await self.backend.call(spec, system, user, schema)
            except asyncio.CancelledError:
                # Cut off. Recorded right here (before the reservation goes), at the prompt's input cost, since
                # Anthropic may bill a request it has already received; then the cancellation goes on.
                cut = deadline is not None and deadline.passed()
                error = CUT_OFF if cut else "cancelled"
                self._record(spec.model, purpose, Usage(), input_cost(spec, system, user), error, message_id, user_id,
                             self._ms(started))
                if cut and deadline is not None and not deadline.urgent and whole:  # see Deadline
                    self._breaker(error)
                log.warning("AI %s call (%s) was cut off: %s", purpose, spec.model, error)
                raise
            duration = self._ms(started)
            parsed = None
            if res.error is None:
                try:
                    parsed = parse(res.text)
                except Exception:  # noqa: BLE001 - an unusable answer is an unavailable AI
                    parsed = None
                if parsed is None:
                    res.error = "invalid JSON" if schema is not None else "unusable reply"
            self._record(res.model or spec.model, purpose, res.usage, res.cost, res.error, message_id, user_id,
                         duration)
        finally:
            self._reserved = max(0.0, self._reserved - held)
        self._breaker(res.error)
        if res.error is not None:
            log.warning("AI %s call (%s) failed: %s", purpose, spec.model, res.error)
            return None, res.error, res.model or spec.model
        return parsed, None, res.model or spec.model

    async def extract(self, model: str, text: str, tokens: list[Token], *, purpose: str = "check",
                      message_id: int | None = None, user_id: int | None = None,
                      deadline: Deadline | None = None) -> Extraction | None:
        """One model's reading of a timing message (purpose: "check" or "rescue"), or None if unavailable.
        `deadline`: the timing check's, which may cut the call off."""
        ext = (await self._run(EXTRACT_CALLS[model], ai_prompts.EXTRACT_SYSTEM, mark_tokens(text, tokens),
                               EXTRACT_SCHEMA, purpose, lambda t: parse_extraction(json.loads(t)),
                               message_id=message_id, user_id=user_id, deadline=deadline))[0]
        if ext is not None:
            log.info("AI reading (%s): %s", model, ext)
        return ext

    async def chat(self, model: str, question: str, context: list[str], name: str, *, user_id: int,
                   message_id: int | None = None, can_escalate: bool = False) -> ChatReply | None:
        """An answer in Billy's persona, or None (also when the money for chat is used up, or what's left of it
        can't pay for this call's worst case). The reply may ask for a stronger model (escalate, only when
        can_escalate) or for the chat history (history_hours: then the reply isn't posted)."""
        if self.backend is None or not self.available("chat"):
            return None
        spec = CHAT_CALLS[model]
        system = ai_prompts.CHAT_SYSTEM if can_escalate else ai_prompts.CHAT_FINAL_SYSTEM
        user = chat_turn(question, context, name)
        # before the player's limit, so a call that doesn't fit doesn't count towards it (_run checks it again)
        if not self.fits(worst_case(spec, system, user)) or not self._chat_allowed(user_id):
            return None
        return (await self._run(spec, system, user, CHAT_SCHEMA, "chat", lambda t: parse_chat(t, can_escalate),
                                message_id=message_id, user_id=user_id))[0]

    def chat_worst_case(self, model: str, question: str, context: list[str], name: str,
                        can_escalate: bool = False) -> float:
        """The most this chat call can cost (worst_case): it's made only when this fits in what's left for chat and
        questions about the past (fits)."""
        system = ai_prompts.CHAT_SYSTEM if can_escalate else ai_prompts.CHAT_FINAL_SYSTEM
        return worst_case(CHAT_CALLS[model], system, chat_turn(question, context, name))

    def history_estimate(self, model: str, user: str) -> float:
        """About what a history call with this user turn costs at most (all its output tokens)."""
        return estimate(HISTORY_CALLS[model], ai_prompts.HISTORY_SYSTEM, user)

    def history_worst_case(self, model: str, user: str) -> float:
        """The most a history call with this user turn can cost (worst_case): it's made only when this fits in
        what's left for chat and questions about the past (fits)."""
        return worst_case(HISTORY_CALLS[model], ai_prompts.HISTORY_SYSTEM, user)

    async def history(self, model: str, user: str, *, message_id: int | None = None,
                      user_id: int | None = None) -> HistoryAnswer:
        """A question about the past, answered from the chat log in `user` (history_turn) in plain text. Its error
        is CHAT_BUDGET when the money for chat and questions about the past is used up, or what's left of it can't
        pay for this call's worst case (history_worst_case)."""
        text, error, answered = await self._run(HISTORY_CALLS[model], ai_prompts.HISTORY_SYSTEM, user, None,
                                                "history", lambda t: t.strip() or None, message_id=message_id,
                                                user_id=user_id)
        return HistoryAnswer(text, answered, error)

    # --- what `billy status` and `billy ai` say
    def _models(self) -> str:
        default = self.model()
        if default == OPUS:
            return f"{display_name(OPUS)} (default, also history), {display_name(SONNET)} for second opinions"
        return f"{display_name(default)} (default), {display_name(OPUS)} for hard ones and history"

    def _spent(self, since: float, limit: float, label: str) -> str:
        cost_, calls = self.store.ai_spend(since)
        line = f"• {label}: {_money(cost_)} of {_money(limit)} ({calls} call{'s' if calls != 1 else ''}"
        split = [f"{display_name(m)} {_money(c)}" for m, c, n in self.store.ai_spend_by_model(since) if n]
        return line + (f": {', '.join(split)})" if split else ")")

    def _last_failure(self) -> str:
        last = self.store.ai_last_call()
        if last is None:
            return ""
        ts, ok, error = last
        now = self.now()
        if ok or now - ts > FAIL_NOTE:
            return ""
        mins = max(1, round((now - ts) / 60))
        return f" • ⚠️ last call failed {mins} min ago ({error_words(error)})"

    def _pace(self) -> str:
        """'• On pace for about $X this month (last 7 days: $Y a day)', with a warning when that reaches the monthly
        limit; "" when nothing was spent this month. The average is over the last D days, D = the days since the
        month started (today as a fraction), at least 1 and at most 7; UTC, like the budget."""
        now = self.now()
        month, _, nxt_month, _ = self._starts(now)
        spent = self.store.ai_spend(month)[0]
        if spent <= 0:
            return ""
        since_start = (now - month) / 86_400
        days = min(7.0, max(1.0, since_start))
        a_day = self.store.ai_spend(now - days * 86_400)[0] / days
        projected = spent + a_day * (nxt_month.timestamp() - now) / 86_400
        start = datetime.fromtimestamp(month, timezone.utc)
        span = "last 7 days" if days >= 7 else f"since {_date(start)}" if since_start >= 1 else "last 24 hours"
        line = f"\n• On pace for about {_money(projected)} this month ({span}: {_money(a_day)} a day)"
        if projected >= self.monthly:
            line += f" ⚠️ over the {_money(self.monthly)} limit"
            if a_day > 0 and spent < self.monthly:
                pause = datetime.fromtimestamp(now + (self.monthly - spent) / a_day * 86_400, timezone.utc)
                line += f": at this pace the AI pauses around {_date(pause)}"
        return line

    def _check_times(self) -> str:
        """'• Timing checks take about 4.2 s (slowest 12.1 s, last 7 days)': the median and the slowest of the
        check and rescue calls with a usable answer (what the deadlines are tuned from); "" without any."""
        took = self.store.ai_durations(self.now() - 7 * 86_400, TIMING_PURPOSES)
        if not took:
            return ""
        return (f"\n• Timing checks take about {statistics.median(took) / 1000:.1f} s "
                f"(slowest {max(took) / 1000:.1f} s, last 7 days)")

    def status_line(self) -> str:
        try:
            default = f" • default model: {display_name(self.model())}"  # also while it isn't running
            if not self.configured and self.start_error:
                return (f"🤖 AI: ⚠️ key set but failed to start ({self.start_error}): `pip install -r requirements.txt`"
                        + default)
            if not self.configured:
                return "🤖 AI: not set up (no API key)" + default
            if not self.enabled():
                return "🤖 AI: off (switched off: `billy ai on`)" + default
            pause = self.paused()
            if pause:
                return f"🤖 AI: ⚠️ paused until {pause}" + default + self._last_failure()
            broken = self._breaker_words()
            if broken is not None:
                mins, n, span, _ = broken
                return f"🤖 AI: ⚠️ paused for {mins} min (AI service errors: {n} in {span} min)" + default
            lane = self.chat_paused()
            if lane is not None:
                return (f"🤖 AI: on for timing checks only until {_date(lane[1])} (chat budget used up)" + default
                        + self._last_failure())
            (month, _), (_, calls) = self.spend()
            return (f"🤖 AI: on • {self._models()} • this month {_money(month)} of {_money(self.monthly)} • "
                    f"today {calls} call{'s' if calls != 1 else ''}" + self._last_failure())
        except Exception:  # noqa: BLE001 - status always answers
            log.exception("Could not make the AI status line")
            return "🤖 AI: ⚠️ status unknown"

    def summary(self) -> str:
        """`billy ai`: on/off, the models and what each is for, this month's and today's cost and calls (also
        per model), where the month is heading and how long timing checks take."""
        if not self.configured and self.start_error:
            return START_FAILED.format(error=self.start_error) + "\n" + default_text(self.model())
        if not self.configured:
            return NOT_SET_UP + "\n" + default_text(self.model())
        month, day, _, _ = self._starts(self.now())
        spent = self._spent(month, self.monthly, "This month") + "\n" + self._spent(day, self.daily, "Today")
        models = models_text(self.model())
        if not self.enabled():
            return ("🤖 **AI is off** (switched off). I use my rules only, and my old small talk. "
                    f"`billy ai on` switches it back on.\n{models}\n{spent}")
        spent += self._pace() + self._check_times()
        pause = self.paused()
        broken = self._breaker_words()
        lane = self.chat_paused()
        default = self.model()
        note = self._last_failure()
        if pause:
            head = f"🤖 **AI is paused until {pause}.** Until then I use my rules only."
        elif broken is not None:
            mins, n, span, last = broken
            head = (f"🤖 **AI is paused for {mins} min**: the AI service {_failed(n, span)} (last: {last}). Until "
                    f"then I use my rules only.")
            note = ""  # the head says it
        elif lane is not None:
            which, back = lane
            head = (f"🤖 **AI is on for timing checks only until {_date(back)}** (chat budget used up): the money for "
                    f"chat and questions about the past is used up {which}, and the rest is kept for timing checks. "
                    f"Until then chat gets my old small talk.")
        elif default == OPUS:
            head = (f"🤖 **AI is on.** {display_name(OPUS)} reads timing messages, chats and answers questions about "
                    f"the past; {display_name(SONNET)} is the second opinion on timing messages.")
        else:
            head = (f"🤖 **AI is on.** {display_name(default)} double-checks timing messages and chats; "
                    f"{display_name(OPUS)} is the second opinion, takes the hard questions and questions about the past.")
        return f"{head}{note}\n{models}\n{spent}\n`billy ai off` switches it off (rules only)."


def models_text(default: str) -> str:
    """The three models, what each is for, and how to pick one (`billy ai`, `billy ai model`)."""
    lines = [f"**Models** (default: **{display_name(default)}**):"]
    for word, model in MODEL_WORDS.items():
        lines.append(f"• `{word}` {display_name(model)}: {MODEL_USE[model]}" + (" ← default" if model == default else ""))
    lines.append("For one message, start it with the word: `billy opus plan our hammer` (`billy think hard ...` = opus). "
                 "`billy ai model opus` changes the default for everyone.")
    return "\n".join(lines)


def default_text(default: str) -> str:
    """One line with the default model, for `billy ai` while the AI isn't running (no key, or it failed to start)."""
    return (f"Default model: **{display_name(default)}** (`billy ai model` shows the choices and changes it; it takes "
            f"effect once the AI runs).")


NOT_SET_UP = (
    "🤖 AI isn't set up: there's no API key. To set it up, put `ANTHROPIC_API_KEY=...` in /opt/billy/.env on the "
    "server, then run `sudo systemctl restart billy`."
)
START_FAILED = (
    "🤖 ⚠️ AI didn't start: the API key is set, but the AI library failed to load ({error}). I use my rules only "
    "until it's fixed: on the server, `/opt/billy/venv/bin/pip install -r /opt/billy/app/requirements.txt`, then "
    "`sudo systemctl restart billy`."
)


def from_env(store: Store, now=time.time) -> AI:
    """The AI for the bot: with a backend when ANTHROPIC_API_KEY is set (the key itself is never logged)."""
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    backend, error = None, None
    if key:
        try:
            backend = Backend(key)
        except Exception as e:  # noqa: BLE001 - e.g. the SDK isn't installed: Billy runs without AI
            error = type(e).__name__
            log.error("AI not available: %s", error)
    ai = AI(backend, store, now=now, start_error=error)
    log.info("AI: %s", "set up" if backend else "not set up (no ANTHROPIC_API_KEY)" if not key else "failed to start")
    return ai
