"""`billy search`: Discord's own message search, with no AI (it costs nothing). No Discord here: bot.py asks Discord
and checks every hit's channel; this reads the command and words every reply.

Phase 1 of docs/design/ai-native.md: the group uses it to find out whether Discord's search is good enough to be
Billy's long-term memory (months or years back), and the AI agent will use it as its search tool later. So what a
search may show is decided by code (bot.py's permissions catch: the audience rule of questions about the past),
never by a model, and every hit is quoted with its date and author, so none can pass for Billy's own answer.
"""

from __future__ import annotations

import logging
import math
import re
import statistics
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime

from billy import history as hist
from billy.clock import SERVER_TZ

SEARCH_LIMIT = 20  # searches per player ...
STATS_LIMIT = 2  # ... and `billy search stats` per player ...
SEARCH_WINDOW = 600  # ... in this many seconds
SEARCH_TIMEOUT = 30  # seconds for a whole search (the router gives up then) ...
STATS_TIMEOUT = 90  # ... and for the stats
DEADLINE_MARGIN = 5  # seconds: bot.py stops asking Discord this long before, so what it found still goes out
REQUEST_TIMEOUT = 15  # seconds for one request to Discord
INDEX_RETRIES = 2  # "not indexed yet" (HTTP 202) is asked again this many times ...
INDEX_WAIT = (1.0, 5.0)  # ... after Discord's retry_after, kept within these seconds
PAGE = 25  # hits per request (Discord's maximum)
PAGES = 3  # pages' worth of hits everyone here may see that a search reads, at most (the hits the permissions catch
#            drops don't count: they never take the place of one that may be shown) ...
MAX_PAGES = 6  # ... and requests per search, at most, whatever is dropped
MAX_HITS = 10  # hits shown, at most
MAX_CONTENT = 1024  # characters of search words (Discord's maximum)
MAX_CHANNEL_IDS = 500  # channels per search (Discord's maximum)
ARCHIVED_THREADS = 100  # archived public threads named per channel (or forum) in a search and the stats ...
LIST_AT_ONCE = 4  # ... listed this many channels at a time ...
LIST_TIMEOUT = 5  # ... within this many seconds in all
SNIPPET = 100  # characters of each hit's text
STATS_CHANNELS = 20  # channels counted one by one in the stats (the busiest) ...
STATS_SHOWN = 10  # ... of which this many are named
# One Discord message (Billy's chunks() splits at 1990), with room for what bot.py may add to it: "✏️ Updated for
# your edit." on top, a late note or "reminders cancelled" below.
MAX_REPLY = 1840
DISCORD_EPOCH = 1_420_070_400_000  # ms: the moment Discord's message ids count from
PUBLIC_THREAD, PRIVATE_THREAD, NEWS_THREAD = 11, 12, 10  # channel types in Discord's JSON

DM_TEXT = "I can only search the server's channels when you ask me in the server."
RULES_ONLY = "🔎 I search Discord's message history when you ask me in the server."
TOO_SLOW = "🔎 The search took too long. Try again in a minute."
BROKEN = "🔎 Something went wrong with the search. Try again in a minute."
NO_ME = "🔎 I couldn't check which channels I can see. Try again in a minute."
NO_ASKER = "🔎 I couldn't check which channels you can see. Try again in a minute."
USAGE = (
    "🔎 **Search** the server's messages (Discord's own search, no AI):\n"
    "• `billy search WW push`: messages with these words (Discord matches whole words)\n"
    "• `from:@Erik`, `from:me`, `from:billy`: who wrote it\n"
    "• `in:#ops`: which channel or thread\n"
    "• `during:2026-03`, `before:2026-03-14`, `after:2025`: when (server time)\n"
    "• `sort:old` (oldest first) or `sort:best` (best match first). Newest first if you don't say.\n"
    "• All together: `billy search WW push from:@Erik in:#ops during:2026-03 sort:old`\n"
    "• `billy search stats`: what I can search, and how it's going\n"
    "I only show messages from channels everyone here can see."
)
SORTS = {"new": "new", "newest": "new", "old": "old", "oldest": "old", "best": "best", "relevant": "best",
         "relevance": "best"}
SORT_WORDS = {"new": "newest first", "old": "oldest first", "best": "best match first"}
_EXAMPLES = {"from": "from:@Erik", "in": "in:#ops", "before": "before:2026-03", "after": "after:2026-03",
             "during": "during:2026-03", "sort": "sort:old"}

log = logging.getLogger("billy")


# --------------------------------------------------------------------------- what can go wrong
class Unclear(ValueError):
    """The command can't be read as written: the message is Billy's ask, with an example."""


class Problem(Exception):
    """A search that can't be done (or failed): the message is the reply, in Billy's words. ask: the player can fix
    it (a name or a channel Billy doesn't know)."""

    def __init__(self, text: str, ask: bool = False) -> None:
        super().__init__(text)
        self.ask = ask


class StillIndexing(Problem):
    """Discord answered "index not yet available" (202) every time."""

    def __init__(self, documents: int | None) -> None:
        so_far = f" ({documents:,} messages so far)" if isinstance(documents, int) else ""
        super().__init__(f"🔎 Discord is still building its search index for this server{so_far}. "
                         f"Try again in a minute.")
        self.documents = documents


class Refused(Problem):
    """403: Discord didn't let Billy search."""

    def __init__(self, status: int) -> None:
        super().__init__(f"🔎 Discord didn't let me search ({status}).")


class Rejected(Problem):
    """400: Discord didn't accept the search; its message says why."""

    def __init__(self, message: str) -> None:
        why = escape(_cut(" ".join(str(message or "").split()), 200)) or "no reason given"
        super().__init__(f"🔎 Discord didn't accept that search ({why}).")


class TooMuch(Problem):
    """429 for longer than discord.py waits by itself."""

    def __init__(self, retry_after: float) -> None:
        super().__init__(f"🔎 Discord says I'm searching too much. Try again in {max(1, math.ceil(retry_after))} s.")


class Trouble(Problem):
    """Any other HTTP error (Discord's side)."""

    def __init__(self, status: int) -> None:
        super().__init__(f"🔎 Discord had trouble with the search ({status}). Try again in a minute.")


def why_stopped(e: Exception) -> str:
    """Why bot.py stopped asking Discord before it was done, in a few words for a footer."""
    if isinstance(e, TooMuch):
        return "Discord says I'm searching too much"
    if isinstance(e, StillIndexing):
        return "Discord is still indexing"
    if isinstance(e, Problem):
        return "Discord said no"
    if isinstance(e, TimeoutError):
        return "Discord was slow"
    return "an error"


# a channel after from: (in: forgotten) or a member after in: (from: forgotten)
WRONG_FROM = "`from:` takes a member, like `from:@Erik`, not a channel: for a channel, write `in:#ops`."
WRONG_IN = "`in:` takes a channel or thread, like `in:#ops`, not a member: for who wrote it, write `from:@Erik`."


def without_mark(name: str) -> str:
    """The name without the ONE ".", ":" or ")" the sentence may have put after it ("from:Kvis.", "(from:Kvis)"), or
    the name as it is: a ")" that closes a "(" of the name stays ("Erik(DE)"), and so does a mark with no name before
    it ("@.")."""
    if name[-1:] in (".", ":", ")") and name[:-1].lstrip("@#"):
        if name[-1] != ")" or name.count(")") > name.count("("):
            return name[:-1]
    return name


def unknown_member(said: str) -> str:
    name = _quoted(said.lstrip("@"))
    return f"I don't know who `{name}` is: write `from:@{name}` and pick them from Discord's list."


def many_members(said: str) -> str:
    name = _quoted(said.lstrip("@"))
    return f"More than one member could be `{name}`: write `from:@{name}` and pick the one from Discord's list."


def unknown_channel(said: str) -> str:
    return f"I don't know a channel called `{_quoted(said)}`."


def cant_read(channel_id: int) -> str:
    return f"I can't search <#{channel_id}> for you: one of us can't read its history."


def not_here(channel_id: int) -> str:
    # a mention, never the name: Discord shows the name only to those who can see the channel
    return f"I can't search <#{channel_id}> for you here: not everyone here can see it. Ask me in <#{channel_id}>."


def age_restricted(channel_id: int) -> str:
    return f"I only search age-restricted channels like <#{channel_id}> when you ask me in one."


def not_for_all(channel_id: int) -> str:
    # asked in the channel itself (or anywhere): some who can see it may not scroll back, so its old messages stay
    return (f"I can't search <#{channel_id}> for you: not everyone who can see it can read its older messages, so I "
            "don't quote them.")


def over_limit(stats: bool) -> str:
    if stats:
        return (f"You've asked for the search stats {_times(STATS_LIMIT)} in the last {SEARCH_WINDOW // 60} minutes. "
                "Give it a little while, then try again.")
    return (f"You've searched {SEARCH_LIMIT} times in the last {SEARCH_WINDOW // 60} minutes. Give it a little "
            "while, then try again.")


def _times(n: int) -> str:
    return {1: "once", 2: "twice"}.get(n, f"{n} times")


def _quoted(text: str) -> str:
    """Text shown inside backticks: none of its own, and not too long."""
    return _cut(text.replace("`", "'"), 60)


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


# --------------------------------------------------------------------------- the command
@dataclass
class Who:
    """A from: filter: kind "id" (a member's id, also from:me), "billy" (Billy himself) or "name" (to look up)."""

    kind: str
    value: int | str
    said: str  # as written, for an ask


@dataclass
class Where:
    """An in: filter: kind "id" (a channel mention) or "name" (a channel's or thread's name, lowercase, no #)."""

    kind: str
    value: int | str
    said: str


@dataclass
class Query:
    text: str = ""  # the words to search for ("" = filters only)
    authors: list[Who] = field(default_factory=list)  # any of them
    channels: list[Where] = field(default_factory=list)  # any of them
    after: float | None = None  # from this moment on (unix time) ...
    before: float | None = None  # ... and before this moment
    when: list[str] = field(default_factory=list)  # the date filters in words: "during March 2026"
    sort: str = "new"  # "new" | "old" | "best"
    stats: bool = False  # `billy search stats`

    def params(self, authors: list[int], channels: list[int], nsfw: bool = False) -> list[tuple[str, str]]:
        """Discord's query parameters (without limit and offset), with the members and channels looked up. A list
        of pairs: a key can repeat (Discord's array query strings). nsfw: also age-restricted channels (Discord
        leaves them out by default; only asked for in one)."""
        out: list[tuple[str, str]] = []
        if self.text:
            out.append(("content", self.text))
        out += [("author_id", str(a)) for a in authors]
        out += [("channel_id", str(c)) for c in channels[:MAX_CHANNEL_IDS]]
        if self.after is not None and self.after * 1000 > DISCORD_EPOCH:
            out.append(("min_id", str(snowflake(self.after) - 1)))  # from that moment on
        if self.before is not None:
            out.append(("max_id", str(snowflake(self.before))))  # before that moment
        if self.sort == "best":
            out.append(("sort_by", "relevance"))
        else:
            out += [("sort_by", "timestamp"), ("sort_order", "asc" if self.sort == "old" else "desc")]
        if nsfw:
            out.append(("include_nsfw", "true"))
        return out


def snowflake(ts: float) -> int:
    """The lowest Discord id of a moment (unix time)."""
    return (int(round(ts * 1000)) - DISCORD_EPOCH) << 22


def snowflake_time(sid: int) -> float:
    """When a Discord id was made (unix time)."""
    return ((int(sid) >> 22) + DISCORD_EPOCH) / 1000


# "search" as the first word (any case), on its own: "search-engine" or "searching" are something else
_HEAD_RE = re.compile(r"^search(?=$|[\s,:;!.?])[\s,:;!.?]*", re.IGNORECASE)
# a message that is a `billy search ...` (also after a model's name, as router.take_model reads it): such hits are
# left out of searches
_COMMAND_MESSAGE_RE = re.compile(
    r"^\s*billy\b[\s,:!]*(?:(?:haiku|sonnet|opus|think\s+hard)(?=[\s,:;!.\-]|$)[,:;!.\-]*[\s,:!]*)?"
    r"search(?=$|[\s,:;!.?])", re.IGNORECASE)
# Billy's answer to a search (also one updated after an edit): all of them start with the magnifier
_SEARCH_REPLY_RE = re.compile(r"^(?:✏️ \*\*Updated for your edit\.\*\*\n)?🔎")
# key:value anywhere, the key in any case, the value right after the colon. A mention after a space is taken too
# ("from: <@1>": what Discord's member list may insert after a space); anything else after a space is an ask.
_FILTER_RE = re.compile(
    r"(?<!\S)(?P<key>from|in|before|after|during|sort):"
    r"(?:(?P<value>\S+)|\s+(?P<mention><(?:@!?|#)\d+>(?:,<(?:@!?|#)\d+>)*[,.;:!?)]*)(?!\S))?",
    re.IGNORECASE,
)
# a list after from: or in: with spaces around its commas ("from:<@1>, <@2>", as picking several from Discord's list
# gives, "from:<@1> , <@2>", or typed: "from:@Erik, @Anna", "from:me, @Kvis", "in:#ops, #war"): made one value,
# "from:<@1>,<@2>", before the filters are read. Any mention, @name, #name, me or billy joins, also one of the wrong
# kind ("from:@Erik, #ops": in: forgotten), which then gets an ask that says so, never a search for the words "#ops".
# Another word after the comma stays a word ("from:@Erik, push").
_LIST_ITEM = r"(?:<(?:@!?|@&|#)\d{1,25}>|[@#][^\s,<>@#]+|(?:me|billy)(?=[\s,.;:!?)]|$))"
_MENTION_LIST_RE = re.compile(rf"(?<!\S)(?:from|in):\s*{_LIST_ITEM}(?:\s*,\s*{_LIST_ITEM})+", re.IGNORECASE)
_COMMA_SPACE_RE = re.compile(r"\s*,\s*")
_ME_OR_BILLY_RE = re.compile(r"^(?:me|billy)\.*$", re.IGNORECASE)
_USER_RE = re.compile(r"^<@!?(\d{1,25})>$")
_CHANNEL_RE = re.compile(r"^<#(\d{1,25})>$")
_DATE_RE = re.compile(r"^(\d{4})(?:-(\d{1,2})(?:-(\d{1,2}))?)?$")
# a mention with punctuation after it ("from:<@1>, in:<#2>."): the punctuation is the sentence's, not the value's
_MENTION_VALUE_RE = re.compile(r"^(<(?:@!?|@&|#)\d{1,25}>)[,.;:!?)]*$")


def is_command(text: str) -> bool:
    """Is a message (after "billy" and a model's name) a `billy search`?"""
    return bool(_HEAD_RE.match(text.strip()))


def is_search_message(content: str) -> bool:
    """Is a message as posted ("billy search ...") a search command?"""
    return bool(_COMMAND_MESSAGE_RE.match(content or ""))


def is_search_reply(content: str) -> bool:
    """Is a message of Billy's his answer to a search (it quotes the words searched for)?"""
    return bool(_SEARCH_REPLY_RE.match(content or ""))


def _midnight(d: date) -> float:
    return datetime(d.year, d.month, d.day, tzinfo=SERVER_TZ).timestamp()  # London never changes clocks at 00:00


def _period(key: str, value: str) -> tuple[float, float, str]:
    """(start, end, in words) of a date written YYYY-MM-DD, YYYY-MM or YYYY, in server time."""
    m = _DATE_RE.match(value)
    try:
        if not m:
            raise ValueError(value)
        y = int(m.group(1))
        if m.group(3):
            day = date(y, int(m.group(2)), int(m.group(3)))
            end = date.fromordinal(day.toordinal() + 1)
            words = f"{day.day} {day:%b %Y}"
        elif m.group(2):
            day = date(y, int(m.group(2)), 1)
            end = date(y + day.month // 12, day.month % 12 + 1, 1)
            words = f"{day:%B %Y}"
        else:
            day, end, words = date(y, 1, 1), date(y + 1, 1, 1), str(y)
        return _midnight(day), _midnight(end), words
    except (ValueError, OverflowError):
        raise Unclear(f"I can't read the date `{_quoted(value)}`. Write it `YYYY-MM-DD`, `YYYY-MM` or `YYYY` (server "
                      f"time), like `billy search WW push {key}:2026-03`.") from None


def _day_words(ts: float) -> str:
    d = datetime.fromtimestamp(ts, SERVER_TZ)
    return f"{d.day} {d:%b %Y}"


def _value(key: str, value: str) -> str:
    """A filter's value without the sentence's punctuation after it ("from:me, in:#ops"). A name keeps a "." (a
    member may be called "j.r."), a date or a sort doesn't. "" (an ask): nothing, or only "@" or "#"."""
    mention = _MENTION_VALUE_RE.match(value)
    if mention:
        return mention.group(1)
    value = value.rstrip(",;!?")
    if key not in ("from", "in"):
        value = value.rstrip(".:)")
    return "" if value in ("@", "#") else value


def _parts(key: str, value: str) -> list[str]:
    """A from: or in: value that lists several, each a mention, an @name, a #name, me or billy ("<@1>,<@2>",
    "@Erik,@Anna", "me,@Kvis", "#ops,#war"), as its parts; anything else as it is (a member's name may have a comma
    in it)."""
    parts = [p for p in value.split(",") if p] if key in ("from", "in") and "," in value else []
    if len(parts) > 1 and all(_MENTION_VALUE_RE.match(p) or (len(p) > 1 and p[0] in "@#") or _ME_OR_BILLY_RE.match(p)
                              for p in parts):
        return [v for v in (_value(key, p) for p in parts) if v]
    return [value]


def parse(text: str, now: float, author_id: int) -> Query | None:
    """`search <words> [filters]` (the text after "billy" and a model's name) -> the query. None: nothing asked
    (the usage text). Raises Unclear with Billy's ask when it can't be read."""
    rest = _HEAD_RE.sub("", text.strip(), count=1)
    if rest.strip(" !?.").lower() == "stats":
        return Query(stats=True)
    rest = re.sub(r"^for\s+", "", rest, flags=re.IGNORECASE)  # "billy search for WW push"
    rest = _MENTION_LIST_RE.sub(lambda m: _COMMA_SPACE_RE.sub(",", m.group(0)), rest)
    q = Query()
    seen: set[str] = set()
    lower: float | None = None
    upper: float | None = None
    for m in _FILTER_RE.finditer(rest):
        key = m.group("key").lower()
        value = _value(key, m.group("value") or m.group("mention") or "")
        if not value:
            raise Unclear(f"Write `{key}:` with what it's for right after the colon, like `{_EXAMPLES[key]}`.")
        if key in ("before", "after", "during", "sort"):
            if key in seen:
                raise Unclear(f"`{key}:` is in there twice: use it once, like `{_EXAMPLES[key]}`.")
            seen.add(key)
        if key == "from":
            for value in _parts(key, value):
                uid = _USER_RE.match(value)
                if uid:
                    q.authors.append(Who("id", int(uid.group(1)), value))
                elif value.startswith("<@&"):
                    raise Unclear("`from:` takes a member, like `from:@Erik`, not a role.")
                elif _CHANNEL_RE.match(value) or (value.startswith("#") and len(value) > 1):
                    raise Unclear(WRONG_FROM)
                elif value.rstrip(".").lower() in ("me", "@me"):  # "@me": written like `from:@Erik`
                    q.authors.append(Who("id", author_id, value))
                elif value.rstrip(".").lower() in ("billy", "@billy"):
                    q.authors.append(Who("billy", 0, value))
                else:
                    q.authors.append(Who("name", value[1:] if value.startswith("@") and len(value) > 1 else value,
                                         value))
        elif key == "in":
            for value in _parts(key, value):
                cid = _CHANNEL_RE.match(value)
                if cid:
                    q.channels.append(Where("id", int(cid.group(1)), value))
                elif _USER_RE.match(value) or value.startswith("<@&") or (value.startswith("@") and len(value) > 1):
                    raise Unclear(WRONG_IN)
                else:
                    q.channels.append(Where("name", value.lstrip("#").lower() or value, value))
        elif key == "sort":
            if value.lower() not in SORTS:
                raise Unclear("`sort:` takes `new` (newest first), `old` (oldest first) or `best` (best match first).")
            q.sort = SORTS[value.lower()]
        else:
            start, end, words = _period(key, value)
            if key == "before":
                upper = start if upper is None else min(upper, start)
            elif key == "after":
                lower = end if lower is None else max(lower, end)
            else:
                lower = start if lower is None else max(lower, start)
                upper = end if upper is None else min(upper, end)
            q.when.append(f"{key} {words}")
    q.text = " ".join(_FILTER_RE.sub(" ", rest).split())
    if len(q.text) > MAX_CONTENT:
        raise Unclear(f"That's too long for Discord's search ({len(q.text)} characters of words, at most "
                      f"{MAX_CONTENT}).")
    if q.sort == "best" and not q.text:
        raise Unclear("`sort:best` ranks messages by the words you search for: add some, like "
                      "`billy search WW push sort:best`.")
    if lower is not None and lower > now:
        raise Unclear(f"Nothing can match yet: that starts on {_day_words(lower)}. For this month so far, write "
                      f"`during:{datetime.fromtimestamp(now, SERVER_TZ):%Y-%m}`.")
    if upper is not None and (upper * 1000 <= DISCORD_EPOCH or (lower is not None and lower >= upper)):
        frm = f"from {_day_words(lower)} on and " if lower is not None else ""
        raise Unclear(f"Nothing can match: that's {frm}before {_day_words(upper)}. For one month, write "
                      f"`during:2026-03`.")
    q.after, q.before = lower, upper
    if not q.text and not q.authors and not q.channels and not q.when:
        return None
    return q


def describe(q: Query) -> str:
    """The query in one line, the names not looked up (tools/probe.py)."""
    if q.stats:
        return "search stats"
    bits = [f"words {q.text!r}" if q.text else "no words"]
    if q.authors:
        bits.append("from " + " or ".join(f"<@{w.value}>" if w.kind == "id" else "Billy" if w.kind == "billy"
                                          else f"name {w.value!r}" for w in q.authors))
    if q.channels:
        bits.append("in " + " or ".join(f"<#{w.value}>" if w.kind == "id" else f"name {w.value!r}"
                                        for w in q.channels))
    bits += q.when
    bits.append(SORT_WORDS[q.sort])
    params = " ".join(f"{k}={v}" for k, v in q.params([], []))
    return " • ".join(bits) + f" • Discord: {params}"


# --------------------------------------------------------------------------- what Discord found
@dataclass
class Hit:
    """One message Discord found, in a channel that passed the permissions catch."""

    message_id: int
    channel_id: int
    ts: float  # when it was posted
    author: str  # the name as found (display name, global name or username): history.who() marks it
    own: bool = False  # Billy's own message
    bot: bool = False  # another bot's or a webhook's
    text: str = ""
    files: list[str] = field(default_factory=list)  # attachment file names
    embeds: int = 0


@dataclass
class Results:
    guild_id: int
    hits: list[Hit] = field(default_factory=list)  # in the order Discord sorted them
    # Discord's total_results (the channels asked for: it can still count hits the catch drops, see SearchLog) and
    # the hits the permissions catch dropped: for paging and the log only, never shown (see _footer)
    total: int = 0
    left_out: int = 0
    # hits that are searches (the question itself too) or Billy's answers to them: they repeat the words searched
    # for, so they'd crowd out what was said
    skipped: int = 0
    indexing: bool = False  # Discord is still indexing older messages
    stopped: str = ""  # why bot.py stopped before it was done ("" = it wasn't stopped)
    capped: bool = False  # more channels and threads than Discord takes: threads were left out before channels
    authors: list[int] = field(default_factory=list)  # the from: members, looked up
    channels: list[int] = field(default_factory=list)  # the in: channels, checked
    # how mentions show in snippets: "@<id>" -> "@Erik", "#<id>" -> "#ops", "&<id>" -> "@officer". A channel only
    # when everyone here may see its name; anything not in here shows as a placeholder.
    names: dict[str, str] = field(default_factory=dict)


@dataclass
class ChannelCount:
    channel_id: int
    count: int
    newest: float | None = None  # its newest message


@dataclass
class Stats:
    """`billy search stats`: what Billy can search for the people here, and what he saw since he started."""

    channels: int = 0  # channels everyone here can see that Billy and the asker can read
    state: str = "ok"  # "ok" | "indexing" | "failed" | "none" (no such channel)
    problem: str = ""  # "failed": why
    total: int | None = None  # messages in those channels
    oldest: float | None = None
    indexed: int | None = None  # "indexing": documents so far
    deep: bool = False  # Discord is still indexing older messages
    counts: list[ChannelCount] = field(default_factory=list)  # the busiest channels, one search each
    not_counted: int = 0  # of those: no count (an error, or no time left)
    why_not: str = ""
    capped: bool = False  # more channels and threads than Discord takes at once (MAX_CHANNEL_IDS): some not counted
    # Since Billy started (SearchLog): searches that asked Discord, and how long Discord took over each one's first
    # page (median and slowest, seconds). Only what doesn't depend on how many pages a search read.
    searches: int = 0
    typical: float | None = None
    slowest: float | None = None
    limit: int | None = None  # Discord's search bucket: requests per window


def pick(group) -> dict | None:
    """One hit of Discord's answer (an array of messages: no surrounding context any more, so its first message,
    or the one marked "hit")."""
    if isinstance(group, dict):
        group = [group]
    if not isinstance(group, list):
        return None
    msgs = [m for m in group if isinstance(m, dict) and str(m.get("id", "")).isdigit()
            and str(m.get("channel_id", "")).isdigit()]
    return next((m for m in msgs if m.get("hit") is True), msgs[0] if msgs else None)


def not_indexed(data) -> bool:
    """Is Discord's answer the 202 "Index not yet available" one (discord.py returns every 2xx's body)?"""
    return isinstance(data, dict) and (data.get("code") == 110000 or ("total_results" not in data
                                                                        and "retry_after" in data))


def index_wait(data) -> float:
    try:
        wait = float(data.get("retry_after") or 0)
    except (TypeError, ValueError):
        wait = 0.0
    return min(INDEX_WAIT[1], max(INDEX_WAIT[0], wait))


# --------------------------------------------------------------------------- since Billy started
class RateLimits(logging.Handler):
    """Counts the 429s discord.py reports for Discord's search (it waits and retries those itself, logging a
    warning on its "discord.http" logger)."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.count = 0

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = record.getMessage()
            if "responded with 429" in text and "/messages/search" in text:
                self.count += 1
        except Exception:  # noqa: BLE001 - counting never breaks logging
            pass


class SearchLog:
    """What Billy saw of Discord's search since he started. `billy search stats` shows only what doesn't depend on
    how many pages a search read: Discord's total can count hits the permissions catch drops (a private thread Billy
    was added to, if Discord counts a channel's threads as its own), so a search can read more pages when much was
    said there, and a request count, the requests' times, the rate limits or the bucket's state would tell (stats,
    search, stats) how much. Those go to the log only (log_line)."""

    def __init__(self) -> None:
        self.searches = 0  # searches that asked Discord (once each, whatever they read)
        self.firsts: deque[float] = deque(maxlen=1000)  # seconds Discord took over each search's first page
        # every request (later pages and the stats' own too): the log only
        self.times: deque[float] = deque(maxlen=1000)  # seconds per answered request (the newest)
        self.requests = 0
        self.not_indexed = 0
        self.rate_limits = RateLimits()
        self.bucket: tuple[int, int, float] | None = None

    def record(self, seconds: float) -> None:
        self.requests += 1
        self.times.append(seconds)

    def first_page(self, seconds: float | None) -> None:
        """A search asked Discord: how long its first page took (None: it failed)."""
        self.searches += 1
        if seconds is not None:
            self.firsts.append(seconds)

    def fill(self, s: Stats) -> Stats:
        s.searches = self.searches
        if self.firsts:
            s.typical, s.slowest = statistics.median(self.firsts), max(self.firsts)
        s.limit = self.bucket[0] if self.bucket is not None else None
        return s

    def log_line(self) -> str:
        """Every request since the restart, for oet's log (numbers only)."""
        timing = (f", typical {statistics.median(self.times):.2f} s, slowest {max(self.times):.2f} s"
                  if self.times else "")
        bucket = ("bucket %d per window, %d left, reset in %.1f s" % self.bucket) if self.bucket else "bucket not seen"
        return (f"searches {self.searches}, requests {self.requests}{timing}, rate limits {self.rate_limits.count}, "
                f"not indexed {self.not_indexed}, {bucket}")


# --------------------------------------------------------------------------- how it shows
# Discord markdown and markup: emphasis, underline, strikethrough, spoilers, code, mentions, timestamps, emoji,
# masked links. Escaped with a backslash (Discord shows the character itself).
_MD_RE = re.compile(r"([\\*_~|`<>\[\]])")
# what only counts at the start of a line (headings, block quotes, lists, "-# " small text)
_LINE_START_RE = re.compile(r"^(\s*)(?:([#>+\-])|(\d+)\.)")
# a link is left as it is (a backslash would break it), up to anything that could start markup ("[" and "]" too:
# a masked link hidden in a link, "https://a.b/[↗](https://c.d)", must not make a second ↗)
_URL_RE = re.compile(r"https?://[^\s<>|`\[\]]+")
# invisible characters that turn text around or hide it: zero-width space, left/right and Arabic letter marks, bidi
# embeddings, overrides and isolates, word joiner, BOM (a reversed line could make a hit's link or author look like
# another's)
_INVISIBLE = (0x061C, 0x200B, 0x200E, 0x200F, *range(0x202A, 0x202F), 0x2060, *range(0x2066, 0x206A), 0xFEFF)
_INVISIBLE_RE = re.compile("[" + "".join(map(chr, _INVISIBLE)) + "]")
_MENTION_RE = re.compile(r"<(@!?|@&|#)(\d{1,25})>|<a?:(\w{1,64}):\d{1,25}>")
# a mention Billy can't name for everyone here: unknown, deleted, or a channel not everyone here can see
_PLACEHOLDER = {"@": "@unknown-user", "&": "@unknown-role", "#": "#unknown-channel"}


def escape(text: str) -> str:
    """Text from a message (or a name) made safe to quote: no markdown or markup of its own can take effect, so it
    can't break Billy's list or its links. Links stay clickable."""
    text = _INVISIBLE_RE.sub("", text)
    out, last = [], 0
    for m in _URL_RE.finditer(text):
        out.append(_MD_RE.sub(r"\\\1", text[last:m.start()]))
        out.append(m.group())
        last = m.end()
    out.append(_MD_RE.sub(r"\\\1", text[last:]))
    escaped = "".join(out)
    m = _LINE_START_RE.match(escaped)
    if m:
        lead = m.group(1)
        mark = f"\\{m.group(2)}" if m.group(2) else f"{m.group(3)}\\."
        escaped = lead + mark + escaped[m.end():]
    return escaped


def plain(text: str, names: dict[str, str]) -> str:
    """A message's text on one line, mentions as names ("@Erik", "#ops", "@officer"; a placeholder when the name
    isn't known or isn't for everyone here), custom emoji as ":name:"."""

    def name(m: re.Match) -> str:
        if m.group(3):
            return f":{m.group(3)}:"
        kind = {"@": "@", "@!": "@", "@&": "&", "#": "#"}[m.group(1)]
        return names.get(f"{kind}{m.group(2)}") or _PLACEHOLDER[kind]

    return " ".join(_MENTION_RE.sub(name, text or "").split())


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"\w+", text) if len(w) > 1] or re.findall(r"\w+", text)


def _first_word(text: str, words: list[str]) -> tuple[int, int] | None:
    """(where, how long) the first of the search words is in the text, any case (whole words first)."""
    best = None
    for whole in (True, False):
        for w in words:
            m = re.search(rf"\b{re.escape(w)}\b" if whole else re.escape(w), text, re.IGNORECASE)
            if m and (best is None or m.start() < best[0]):
                best = (m.start(), m.end() - m.start())
        if best is not None:
            return best
    return None


def snippet(hit: Hit, words: list[str], names: dict[str, str], width: int = SNIPPET) -> str:
    """About `width` characters of a hit's text around the first search word, "…" where it's cut; escaped."""
    text = plain(hit.text, names)
    if not text:
        if hit.files:
            return escape(_cut("📎 " + ", ".join(" ".join(f.split()) for f in hit.files), width))
        return "(embed)" if hit.embeds else "(no text)"
    if len(text) <= width:
        return escape(text)
    found = _first_word(text, words)
    at, size = found if found is not None else (0, 0)
    start = max(0, min(at - (width - size) // 2, len(text) - width))
    end = min(len(text), start + width)
    if start > 0:  # start and end on a word boundary, if there's one close by
        space = text.find(" ", start, min(at, start + 20))
        start = space + 1 if space != -1 else start
    if end < len(text):
        space = text.rfind(" ", max(at + size, end - 20), end)
        end = space if space != -1 else end
    piece = text[start:end].strip()
    return ("…" if start > 0 else "") + escape(piece) + ("…" if end < len(text) else "")


def when(ts: float, now: float) -> str:
    """'14 Mar 14:02' this year, '14 Mar 2025 14:02' in other years: server time."""
    d = datetime.fromtimestamp(ts, SERVER_TZ)
    year = "" if d.year == datetime.fromtimestamp(now, SERVER_TZ).year else f" {d.year}"
    return f"{d.day} {d:%b}{year} {d:%H:%M}"


def _or(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " or " + items[-1]


def _some(items: list[str], shown: int = 5) -> str:
    """'a, b or c'; past `shown` items 'a, b, c, d, e or 3 more', so the head stays short."""
    return _or(items[:shown] + [f"{len(items) - shown} more"]) if len(items) > shown else _or(items)


def _filters(q: Query, res: Results) -> str:
    """The filters in words: "from @Erik or @Anna in #ops during March 2026" (mentions: Discord shows each viewer
    only the names they may see, and Billy's replies never ping)."""
    bits = []
    if res.authors:
        bits.append("from " + _some([f"<@{a}>" for a in res.authors]))
    if res.channels:
        bits.append("in " + _some([f"<#{c}>" for c in res.channels]))
    return " ".join(bits + q.when)


def hit_line(n: int, hit: Hit, res: Results, words: list[str], now: float) -> str:
    """'**1.** 14 Mar 14:02 · **Erik** · #ops: …the text… [↗](link)': its number, date and author first, so no hit
    can pass for Billy's own answer (his own messages show as "Billy (this bot)")."""
    author = escape(hist.who(hit.author, own=hit.own, bot=hit.bot))
    link = f"https://discord.com/channels/{res.guild_id}/{hit.channel_id}/{hit.message_id}"
    return (f"**{n}.** {when(hit.ts, now)} · **{author}** · <#{hit.channel_id}>: "
            f"{snippet(hit, words, res.names)} [↗]({link})")


def _footer(q: Query, res: Results) -> str:
    """Nothing in a reply depends on the hits the permissions catch dropped: Discord's total, how many were left
    out, or how long it took (more pages are read when much is left out) would tell the people here how much was
    said about it in channels they can't see. A player could ask "billy search kick erik" in #general and learn from
    a count that the officers talked about it."""
    bits = [SORT_WORDS[q.sort], "only channels everyone here can see"]
    if len(res.hits) >= MAX_HITS:
        bits.append("there may be more: add words or filters")
    if res.skipped:
        bits.append(f"skipped {_plural(res.skipped, 'search message')}")
    if res.capped:
        bits.append(f"searched {MAX_CHANNEL_IDS} channels and threads: channels first, the most recently active first")
    if res.stopped:
        bits.append(f"stopped early: {res.stopped}")
    if res.indexing:
        bits.append("Discord is still indexing older messages")
    return "-# " + " • ".join(bits)


def results_text(q: Query, res: Results, now: float, limit: int = MAX_REPLY) -> str:
    """The reply: what was searched, up to MAX_HITS hits (as many as fit in one message), a footer."""
    words = _words(q.text)
    shown = f"**{escape(_cut(q.text, 150))}**" if q.text else ""
    filters = _filters(q, res)
    footer = _footer(q, res)
    if not res.hits:
        what = f"for {shown}" + (f" {filters}" if filters else "") if shown else f"{filters}"
        if q.text:
            tip = "Discord matches whole words: try fewer or other words, or other filters."
        else:
            tip = "Try other filters."
        return f"🔎 Nothing found {what}.\n{tip}\n{footer}"
    head = "🔎 " + (shown + (f" {filters}" if filters else "") if shown else f"Messages {filters}")
    lines = [hit_line(i, h, res, words, now) for i, h in enumerate(res.hits, 1)]
    out = [head]
    size = len(head) + 1 + len(footer)
    for i, line in enumerate(lines):
        rest = len(lines) - i - 1
        more = len(f"\n+{rest} more that didn't fit") if rest else 0
        if size + 1 + len(line) + more > limit:
            break
        out.append(line)
        size += 1 + len(line)
    rest = len(lines) - (len(out) - 1)
    if rest:
        out.append(f"+{rest} more that didn't fit")
    out.append(footer)
    text = "\n".join(out)
    return text if len(text) <= limit else text[: limit - 1] + "…"  # never more than one message


def _plural(n: int, word: str) -> str:
    return f"{n:,} {word}{'s' if n != 1 else ''}"


def stats_text(s: Stats, now: float, limit: int = MAX_REPLY) -> str:
    """`billy search stats`: does it work, how much is there, the busiest channels, how many searches since he
    started and how fast Discord answers their first page, and Discord's search limit. The channels named are only
    ones everyone here can see, and nothing depends on hits in other channels (SearchLog)."""
    lines = ["🔎 **What I can search** (channels everyone here can see)"]
    if s.state == "none":
        lines.append("• No channel here is one that everyone here can see and I can read.")
    elif s.state == "ok":
        lines.append(f"• Works ✅ • {_plural(s.total or 0, 'message')}"
                     + (f" • oldest: {_day_words(s.oldest)}" if s.oldest is not None else ""))
    elif s.state == "indexing":
        so_far = f" ({s.indexed:,} messages so far)" if isinstance(s.indexed, int) else ""
        lines.append(f"• ⏳ Discord is still building its search index for this server{so_far}")
    else:
        lines.append(f"• ❌ {s.problem.removeprefix('🔎 ')}")
    if s.deep:
        lines.append("• Discord is still indexing older messages")
    if s.counts:
        top = sorted(s.counts, key=lambda c: c.count, reverse=True)[:STATS_SHOWN]
        parts = [f"<#{c.channel_id}> {c.count:,}" + (f" (latest {when(c.newest, now)})" if c.newest else "")
                 for c in top]
        more = s.channels - len(top)
        lines.append("• " + " • ".join(parts) + (f" • + {_plural(more, 'more channel')}" if more > 0 else ""))
    if s.not_counted:
        lines.append(f"• Couldn't count {_plural(s.not_counted, 'channel')} ({s.why_not or 'an error'})")
    since = f"• Since my restart: {s.searches:,} search{'es' if s.searches != 1 else ''}"
    if s.typical is not None and s.slowest is not None:
        since += f" • Discord's first answer to each: typically {s.typical:.1f} s, slowest {s.slowest:.1f} s"
    lines.append(since)
    lines.append(f"• Discord's search limit: {s.limit} requests per window" if s.limit is not None
                 else "• Discord's search limit: not seen yet")
    if s.capped:
        lines.append(f"-# Counted {MAX_CHANNEL_IDS} channels and threads (Discord's limit): channels first, the most "
                     "recently active first.")
    lines.append(f"-# Each channel is counted with its threads and forum posts (of the archived ones, the newest "
                 f"{ARCHIVED_THREADS}).")
    text = "\n".join(lines)
    return text if len(text) <= limit else text[: limit - 1] + "…"
