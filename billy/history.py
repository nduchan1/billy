"""The chat log for questions about the past ("what did we decide about the op yesterday?"). No Discord here:
bot.py reads the channels (only those both Billy and the asking player can read) and hands over plain lines;
this turns them into the log the AI reads, within the limits, keeping the newest messages when it has to cut.
"""

from __future__ import annotations

import functools
import re
from dataclasses import dataclass, field
from datetime import datetime

from billy import lookalikes
from billy.clock import SERVER_TZ

MAX_HOURS = 168  # a week back at most
MAX_MESSAGES = 4000  # in the whole log ...
MAX_PER_CHANNEL = 1500  # ... and read from one channel
MAX_CHARS = 350_000  # characters of log (about 100,000 tokens)
OWN_CHARS = 200  # Billy's own messages are cut to this many characters ...
OTHER_CHARS = 600  # ... everyone else's to this many
READ_TIMEOUT = 60  # seconds: then the reading is given up and what was read is used (marked as cut)
PARALLEL = 4  # channels read at once

# the tag the log goes in (ai.history_turn): nobody can open or close it from inside a message
_TAG_RE = re.compile(r"<\s*/?\s*chat_log\b[^>]*>?", re.IGNORECASE)
OWN_NAME = "Billy (this bot)"  # Billy's own lines: only these are his answers (the prompt says so)


class HistoryError(Exception):
    """The chat couldn't be read; the message says why, in a few words a player can read."""


def strip_tags(text: str) -> str:
    """The text without any chat_log tag, also none that taking one out would make ('<chat<chat_log>_log>')."""
    while True:
        stripped = _TAG_RE.sub("", text)
        if stripped == text:
            return stripped
        text = stripped


def stamp(ts: float) -> str:
    """'Tue 3 Dec 14:02', in Travian server time (London)."""
    d = datetime.fromtimestamp(ts, SERVER_TZ)
    return f"{d:%a} {d.day} {d:%b %H:%M}"


def short_stamp(ts: float) -> str:
    """'Tue 14:02', in Travian server time (London)."""
    return datetime.fromtimestamp(ts, SERVER_TZ).strftime("%a %H:%M")


_LIKE_BILLY_RE = re.compile(r"bllly|thls\s*bot")  # "billy" and "this bot" as lookalikes.skeleton reads them


@functools.lru_cache(maxsize=4096)  # names come back line after line
def looks_like_billy(name: str) -> bool:
    """Would people read "billy" or "this bot" in the name? Checked on what they see (lookalikes.skeleton): anything
    that shows as nothing taken out (zero-width spaces and joiners, soft hyphens, bidi marks, variation selectors,
    fillers, narrow spaces, accents), compatibility forms folded (full-width or bold letters), lookalike letters as
    the letters they look like (Unicode's list of confusables and Billy's own picks). A vertical line mark on a blank
    shows as a line, so it is read both as an l and as the blank (lookalikes.readings); a name with more of those than
    can be read every way is marked."""
    readings = lookalikes.readings(name or "")
    return readings is None or any(_LIKE_BILLY_RE.search(reading) for reading in readings)


def who(name: str, *, own: bool = False, bot: bool = False) -> str:
    """How an author shows in the log (and a reply's "reply to ..."): Billy's own messages as "Billy (this bot)",
    which nobody else can be: a player whose name reads "billy" (or "this bot") shows as "<name> (a player, not
    the bot)", other bots and webhooks as "<name> (bot)" (or "(another bot, not Billy)"). So no one can pass for
    Billy and his computed times, also not with invisible characters or lookalike letters (looks_like_billy)."""
    if own:
        return OWN_NAME
    raw = strip_tags(name or "")
    name = " ".join(raw.split()) or "?"
    like_billy = looks_like_billy(raw)  # before split() makes a narrow space a normal one
    if bot:
        return f"{name} (another bot, not Billy)" if like_billy else f"{name} (bot)"
    return f"{name} (a player, not the bot)" if like_billy else name


@dataclass
class Line:
    """One message, as read from Discord."""

    ts: float  # when it was posted (unix time)
    author: str  # display name (how it shows: who())
    text: str  # the text (mentions as names)
    reply_to: str | None = None  # whoever it replies to, as it shows (who())
    files: list[str] = field(default_factory=list)  # attachment file names
    own: bool = False  # Billy's own message
    bot: bool = False  # another bot's (or a webhook's) message


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def render(line: Line) -> str:
    """'[Tue 3 Dec 14:02] Kvis (reply to Ann): text [attachment: map.png]' on one line."""
    text = " / ".join(" ".join(part.split()) for part in strip_tags(line.text).splitlines() if part.strip())
    text = _cut(text, OWN_CHARS if line.own else OTHER_CHARS)
    files = " ".join(f"[attachment: {' '.join(strip_tags(f).split())[:100]}]" for f in line.files)
    body = " ".join(x for x in (text, files) if x)
    author = who(line.author, own=line.own, bot=line.bot)
    reply = f" (reply to {' '.join(strip_tags(line.reply_to).split())})" if line.reply_to else ""
    return f"[{stamp(line.ts)}] {author}{reply}: {body}"


@dataclass
class History:
    """The log for the AI and what the footer says about it."""

    body: str  # "#channel" sections, oldest first inside each
    messages: int  # messages in the log
    channels: list[str]  # the channels that have messages in the log, in the order of the log
    start: float  # what the log covers from: the start of the time asked about, or the oldest message kept when cut
    end: float  # until when (the question)
    cut: bool  # older messages were left out (the limits, or the reading took too long)
    not_read: list[str] = field(default_factory=list)  # channels nothing could be read from (an error, no time left)
    left_out: int = 0  # channels left out because not everyone who sees the answer can see them (asked there: read)
    unquoted: int = 0  # other channels left out because not everyone who can see them may read their history
    here_unquoted: bool = False  # the channel the question was asked in is left out for that reason


def build(sections: list[tuple[str, list[Line]]], *, start: float, end: float, cut: bool = False,
          floor: float | None = None, not_read: list[str] | tuple[str, ...] = (), left_out: int = 0,
          unquoted: int = 0, here_unquoted: bool = False,
          max_messages: int | None = None, max_chars: int | None = None) -> History:
    """The log from each channel's messages (label, lines in any order). Over the limits, the NEWEST messages
    are kept, whichever channel they are in, and the log says it was cut.

    floor: the reading stopped part-way in a channel (its limit, an error, the time ran out), so what it has
    goes back to `floor` only: older lines from every other channel are dropped too, and the log is one window
    (from `floor`) that is complete in every channel read, never one that claims more than was read. not_read:
    channels nothing could be read from, named in the log. left_out, unquoted, here_unquoted: the channels left out
    (see History)."""
    max_messages = MAX_MESSAGES if max_messages is None else max_messages
    max_chars = MAX_CHARS if max_chars is None else max_chars
    if floor is not None and floor > start:
        start, cut = floor, True
        sections = [(label, [line for line in lines if line.ts >= floor]) for label, lines in sections]
    newest_first = sorted(((line.ts, i, j, line) for i, (_, lines) in enumerate(sections) for j, line in enumerate(lines)),
                          key=lambda e: e[:3], reverse=True)
    labels = [" ".join(strip_tags(label).split()) or "#?" for label, _ in sections]
    kept: dict[int, list[tuple[float, int, str]]] = {}
    chars = count = 0
    for ts, i, j, line in newest_first:
        text = render(line)
        need = len(text) + 1 + (0 if i in kept else len(labels[i]) + 2)  # a new section adds its "#name" line
        if count >= max_messages or chars + need > max_chars:
            cut = True
            break
        kept.setdefault(i, []).append((ts, j, text))
        chars += need
        count += 1
    order = [i for i in range(len(sections)) if i in kept]
    parts = []
    for i in order:
        lines = [text for _, _, text in sorted(kept[i])]  # oldest first
        parts.append(labels[i] + "\n" + "\n".join(lines))
    oldest = min((ts for i in order for ts, _, _ in kept[i]), default=None)
    shown_from = oldest if cut and oldest is not None else start
    unread = [" ".join(strip_tags(label).split()) or "#?" for label in not_read]
    return History("\n\n".join(parts), count, [labels[i] for i in order], shown_from, end, cut, unread, left_out,
                   unquoted, here_unquoted)
