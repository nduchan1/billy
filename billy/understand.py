"""Turn a free-text 'billy ...' message into a timing request, without AI.

How a time gets its role (landing, send, travel, his return):
- A keyword next to it: before it ("land 19:04:59"), or after it in the same clause
  ("19:04:59 is the hit", "3:06:08 travel"). Clauses are split at , ; ! ? newlines etc.
- Weak keywords ('at', 'for', 'need', 'run') only count right before the time.
- Direction: normally Billy is given the landing (or finish) time and works out the send
  (or build start) time. When the message clearly gives the SEND time ("sent at 15:58:51",
  "15:58:51 + 3:06:08", "when does it land?"), Billy works forwards to the landing time.

Safety rules (Billy ASKS instead of guessing):
- A time with no keyword is only taken as the landing/send time when every other word in the
  message is understood (neutral words, keywords that were used, labels in a list).
- The landing/send time must look like a clock (two-digit hours, with seconds) whenever it was
  guessed, and whenever a travel time looks more like a clock than it does.
- Any unlabeled clock-looking time left over, a landing/send time without seconds, two
  landing times, a send and a landing time together, am/pm, or "1 s after": Billy asks.
"""

from __future__ import annotations

import bisect
import functools
import re
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Sequence

# A colon next to a time is fine ("land:19:04:59", "19:04:59: A12 ..."); a digit chain is not.
TIME_RE = re.compile(r"(?<!\d)(?<!\d:)(\d{1,3}):(\d{2})(?::(\d{2}))?(?!\d)(?!:\d)")

# Clause breaks between times. ':' and '.' only when followed by a space (not "A.12", "land:19").
# (?<!\s)\s++: a long run of spaces is tried once, not from each of its spaces (no quadratic time)
_BREAK_RE = re.compile(r"[,;!?\n]|\.(?=\s|$)|:(?=\s|$)|\s[-–]\s|(?<!\s)\s++(?:and|then)\s+")

_PRESENT = (
    "send|sends|sending|leave|leaves|leaving|depart|departs|departing|launch|launches|launching"
    "|go|goes|going|fire|fires|firing|dispatch|dispatches|dispatching|click|clicks|clicking"
    "|start|starts|starting|begin|begins|beginning|queue|queues|queuing|queueing"
    "|build|builds|upgrade|upgrades|upgrading|construct|constructs|constructing"
)
_PAST = (
    "sent|sendt|sended|left|went|gone|departed|launched|fired|dispatched|clicked|pressed"
    "|started|began|begun|queued|upgraded|built|constructed|out|(?:is|are|was|were|went)\\s+off"
)
_PAST_BARE = (
    r"leaves|leaving|departs|departing|launches|"
    r"sent|sendt|sended|went(?:\s+out)?|gone|departed|departure(?:\s+time)?|launched|fired|dispatched"
    r"|clicked|pressed|started|began|begun|queued|left|(?:is|was|been)\s+out(?:\s+since)?|out\s+since|went\s+away"
    r"|(?:is|are|was|were|went)\s+off"
    r"|on\s+(?:its|the|their|my)\s+way(?:\s+since)?"
)
# The send already happened ("sent at", "def left 15:58:51", "was out since"): the latest such time is meant.
_SENT_PAST_RE = re.compile(
    r"(?<!\w)(?:sent|sendt|sended|left|went|gone|departed|launched|fired|dispatched|clicked|pressed|started|began"
    r"|begun|queued|upgraded|built|constructed|(?:is|are|was|were|been)\s+(?:off|out)|out\s+since"
    r"|on\s+(?:its|the|their|my)\s+way)(?!\w)"
)
_SEND_WORDS = rf"{_PRESENT}|{_PAST}|departure"
_LANDING = (
    r"land\w*|arriv\w*|hits?|hitting|impact\w*|reach\w*|there|get|gets|getting|finish\w*|done|complet\w*"
    r"|ready|cut|cuts|cutting|make|makes|snipe\w*|catch\w*|same"
)
_ATTACK_NOUNS = r"against|attack\w*|atk|nuke|waves?|chiefs?|incoming\w*|hits?"
_STOP_PRESENT = (
    rf"to|so|that|and|then|but|which|when|if|must|should|needs?|has|have|for|list|times?|{_LANDING}|{_ATTACK_NOUNS}"
)
_STOP_PAST = r"to|so|that|then|but|which|when|if|for|list|times?"
_GAP_PRESENT = rf"(?:\s+(?!(?:{_STOP_PRESENT})\b)[\w'-]+){{0,5}}?"
_GAP_PAST = rf"(?:\s+(?!(?:{_STOP_PAST})\b)[\w'-]+){{0,6}}?"

TARGET_WORDS = (
    r"land\w*|arriv\w*|hits?|hitting|impact\w*|finish\w*|done|complet\w*|ready|incoming|cut|cuts|cutting"
    r"|snipe\w*|eta|(?:be|get|gets|getting)\s+there|same\s+(?:second|sec|time)(?:\s+as)?"
    r"|arr|ldg|lnd|lnds|comes?|coming(?:\s+in)?|incomings|incomm\w*|inc|incs|target|under\s+attack|attacked"
)
DURATION_WORDS = (
    r"travel\w*|trvl|trav|tvl|tt|takes?|taking|took|duration|away|build\s*time|bt"
    r"|(?:land\w*|arriv\w*|hits?|hitting|done|finish\w*|ready|there)\s+in"
)
RETURN_WORDS = (
    r"return\w*|ret|rtn|back\s+home|(?:go|goes|going|get|gets|getting|got|way|come|comes|coming|walk\w*|run\w*)"
    r"\s+(?:back\s+)?home|(?:get|gets|getting|go|goes|going|come|comes|coming|way)\s+back|(?:home|back)\s+in"
)
# Says "follow-home" outright. A bare "follow" ("before the chiefs follow", "follow-up") does not;
# otherwise follow-home mode needs a time labelled as his return.
FOLLOW_WORD_RE = re.compile(
    r"\bfollow(?:s|ing)?\s*-?\s*(?:home|back|him|them|his|her|their|it)\b|\bfollowhome\b|^\s*follow\b(?!\s*-?\s*ups?\b)"
    r"|\bcatch\s+(?:him|them|his\s+\w+)\s+(?:at\s+|back\s+)?home\b|\b(?:his|their)\s+(?:troops\s+)?(?:return|ret)\b"
    r"|\bwhen\s+(?:they|he|his\s+\w+|their\s+\w+)\s+(?:get|gets|come|comes|go|goes|are|is|arrive\w*)\s+(?:back\s+)?home\b"
    r"|\bwhen\s+(?:they|he|his\s+\w+|their\s+\w+)\s+(?:get|gets|come|comes)\s+back\b|\bwhen\s+(?:they|he)\s+return"
)
# A bare "follow" also says it, unless a subject comes before it ("before the chiefs follow").
_BARE_FOLLOW_RE = re.compile(r"\bfollow\b(?=\s*(?:$|[:,()!?.]|\d|pls\b|please\b|plz\b))")  # "... 7:29 follow pls"
_FOLLOW_SUBJECT_RE = re.compile(
    r"\b(?:chiefs?|senators?|chieftains?|nomarchs?|they|waves?|attacks?|cleaners?|nukes?|which|that|will|to|then|rams?"
    r"|catas?|fakes?|reals?|troops|off|def|the|a|i|we|you|our|my|cut)\s+$"
)
# Masked once the mode is known, so their "home"/"back" can't label a time.
FOLLOW_PHRASE_RE = re.compile(
    r"\bfollow(?:s|ing)?(?:\s*-?\s*(?:home|back)|\s+(?:him|them|it|his\s+\w+|their\s+\w+)(?:\s+(?:back\s+)?home|\s+back)?)?\b"
    r"|\bfollowhome\b|\bcatch\s+(?:him|them|his\s+\w+)\s+(?:at\s+|back\s+)?home\b"
    r"|\bwhen\s+(?:they|he|his\s+\w+|their\s+\w+)\s+(?:get|gets|come|comes|go|goes|are|is|arrive\w*)\s+(?:back\s+)?home\b"
    r"|\bwhen\s+(?:they|he|his\s+\w+|their\s+\w+)\s+(?:get|gets|come|comes)\s+back\b"
)
BUILD_RE = re.compile(r"\b(?:build\w*|construct\w*|upgrad\w*|queue\w*|bt)\b|\bbt(?=\d)")  # also "bt1:20:00", "bt1h20m"
# A building that must be done/finished: build mode, even with "before the attack" in the clause
BUILD_SUBJECT_RE = re.compile(
    r"\b(?:palace|residence|resi|wall|palisade|building|treasury|castle|wonder|ww|granary|warehouse|sawmill|bakery"
    r"|res|cranny|barracks|stable|workshop|academy|smithy|embassy|market\w*)\b(?:\s+[\w']+){0,3}?\s+"
    r"(?:must\s+(?:be\s+)?|needs?\s+to\s+(?:be\s+)?|to\s+be\s+|has\s+to\s+(?:be\s+)?)?(?:done|finish\w*|ready|complete\w*)\b"
)
BUILDING_NAME_RE = re.compile(
    r"\b(?:palace|residence|resi|wonder|ww|treasury|castle|wall|palisade|granary|warehouse|barracks|stable|workshop"
    r"|academy|smithy|armou?ry|marketplace|market|embassy|main\s+building|mb|rally\s+point|rp|mansion|town\s+hall"
    r"|trade\s+office|cranny|brewery|trapper|stonemason|tournament\s+square|ts|great\s+(?:barracks|stable)|gb|gs"
    r"|sawmill|brickyard|clay\s+pit|iron\s+(?:foundry|mine)|grain\s+mill|bakery|woodcutter|cropland|horse\s+drinking\s+trough"
    r"|hdt|hero'?s\s+mansion|fields?|cropper|building)\b"
)
# a row's own words that make it a troop row or a building row ("my tt 3:06:08" vs "wall bt 1:00:00")
_TROOP_ROW_RE = re.compile(
    r"\b(?:tt|travel\w*|trvl|trav|tvl|def|deff|defen[cs]e|reinf\w*|attack\w*|atk|catas?|catapult\w*|rams?|chiefs?"
    r"|senators?|troops?|waves?|nukes?|cleaners?|hero|off|offs|scouts?|hammers?|anvils?|fakes?)\b"
)
_BUILD_ROW_RE = re.compile(r"\b(?:build\w*|construct\w*|upgrad\w*|queue\w*|bt|train\w*)\b|\bbt(?=\d)")
TROOP_RE = re.compile(
    r"\b(?:land\w*|arriv\w*|hits?|travel\w*|tt|sen[dt]\w*|def\w*|deff|attack\w*|atk|catas?|catapult\w*|rams?"
    r"|chiefs?|senators?|troops?|waves?|nuke|cleaners?|hero)\b"
)


def _rx(p: str, tail: str = r"(?!\w)") -> re.Pattern:
    return re.compile(rf"(?<!\w)(?:{p}){tail}")


@dataclass(frozen=True)
class _Spec:
    role: str
    rx: re.Pattern
    adj: str = "any"  # "any" | "tight" (right before the time) | "near" (<= 3 words, same clause)
    pre: bool = True  # may label the time after it
    post: bool = True  # may label the time before it
    weak: bool = False  # only a preposition ('at', 'for'): low confidence
    bare: bool = False  # bare past-tense send word: only for clock-looking times
    noun: bool = False  # an attack noun right before the time ("nuke 19:04:59")


_SPECS = [
    _Spec("target", _rx(TARGET_WORDS)),
    _Spec("target", re.compile(r"(?<!\w)(?:at(?!\w)|@)"), adj="tight", post=False, weak=True),
    _Spec("target", _rx(r"for(?:\s+the)?"), adj="tight", post=False, weak=True),
    _Spec(
        "target",
        _rx(r"(?:sen[dt]\w*|start\w*)\s+(?:times?\s+for|list\s+for|times|list)(?:\s*(?:at|:))?"),
        adj="tight", post=False,
    ),
    _Spec(
        "target",
        _rx(r"(?<!my\s)(?<!our\s)(?:nuke|attack|atk|chiefs?|incoming|inc|wave|cleaners?|hammer|real|fake)"),
        adj="tight", post=False, noun=True,
    ),
    _Spec("target", _rx(r"(?:def|deff|reinf\w*)\s+(?:for|to)(?:\s+[\w'-]+)?"), adj="tight", post=False, weak=True),
    _Spec("duration", _rx(DURATION_WORDS)),
    _Spec("duration", _rx(r"needs?|run\w*|walk\w*"), adj="tight", post=False),
    _Spec("return", _rx(RETURN_WORDS)),
    _Spec(
        "send",
        _rx(rf"(?:{_PRESENT}){_GAP_PRESENT}(?:\s+at(?!\w)|\s*@)|(?:{_PAST}){_GAP_PAST}(?:\s+(?:at|on)(?!\w)|\s*@)", tail=""),
        adj="tight", post=False,
    ),
    _Spec(
        "send",
        _rx(r"(?:my|the|our)\s+(?:send|start|departure)\s+time\s*(?:is|was|=|:)|(?:send|start|departure)\s+time\s*(?:is|was|=)"
            r"|(?:my|the)\s+send\s*(?:is|was|=|:)"),
        adj="tight", post=False,
    ),
    _Spec("send", _rx(rf"(?:{_PAST_BARE})(?!\s+(?:me|us|you|him|her)\b)"), adj="near", bare=True),
    _Spec("maybe_send", _rx(_PRESENT), post=False),
]
_FOLLOW_SPECS = [_Spec("return", _rx(r"home|back"))]

# what an order "send X" / "launch X" sends: a count, troops, a place ("19:04:59 send 500 def" is not a send-time label)
_ORDER_OBJ = (
    r"[~x#]?\s*\d|(?:a|an|some|another|one|two|three|four|five|ten|from|your|ur|his|their|nukes?|hammers?|chiefs?|senators?"
    r"|chieftains?|nomarchs?|cats?|catas?|catapults?|rams?|fakes?|reals?|scouts?|spears?\w*|phalanx\w*|swords?\w*|clubs?\w*"
    r"|axe\w*|legio\w*|praet\w*|praes?|imperian\w*|imps?|equites|eis?|ecs?|tks?|paladins?|druid\w*|haeduans?|theutates|hero"
    r"|waves?|cleaners?|clear|army|stack|anvil|settlers?)\b"
)
# Right after a time: "15:58:51 send", "15:58:51 was my send", "19:04:59 is the hit".
_POSTFIX_SEND_RE = re.compile(
    r"^\s*(?:(?:is|was|=|:)\s*)?(?:(?:my|the|our)\s+)?"
    rf"(?:send(?!\s+(?:def|deff|troops|all|off|everything|the|my|our|reinf\w*|it|them|now|asap|{_ORDER_OBJ}))|sent"
    rf"|start(?!\s+(?:the|building|build|upgrad))|started|departure|launch(?!\s+(?:def|deff|troops|all|off|everything|the|my|our"
    rf"|reinf\w*|it|them|now|asap|{_ORDER_OBJ}))|launched)\b"
    r"|^\s*(?:(?:my|the|our)\s+)?(?:attack|atk|def|deff|troops|wave|nuke|off|cleaners?|chiefs?|everything|all)\s+"
    r"(?:sent|left|leaves|leave|leaving|went|goes|go|going|gone|away|launched|launches|departed|departs|fired|dispatched"
    r"|out|(?:is|was|went)\s+off)\b"
)
_POSTFIX_TARGET_RE = re.compile(
    r"^\s*(?:(?:is|was|=|:)\s*)?(?:(?:my|the|our|his|their)\s+)?"
    r"(?:hit|hits|attack|attacks|atk|landing|land|lands|wave|waves|chiefs?|nuke|op|cut|snipe|incoming|arrival|impact|finish)\b"
    r"(?!\s+(?:sent|send|left|leaves|leave|leaving|went|goes|go|going|gone|away|out|launched|launches|departed|departs"
    r"|fired|dispatched|is\s+off)\b)"
)
# \w*+ (possessive): glued "approxapprox..." can be read only one way, so a failed match can't backtrack exponentially
_TIGHT_FILL_RE = re.compile(r"(?:\s|exactly|exact|around|about|approx\w*+|~|:|=|-)*")

# --- questions: masked before roles are given ------------------------------------------------
_AUX = r"do|does|did|should|shall|must|can|could|will|would|to|need|needs|have|has|is|are|am|was"
_DEPART = r"sen[dt]\w*|leav\w*|left|go|goes|going|went|start\w*|launch\w*|depart\w*|move|moving|begin\w*|fire|click\w*"
_LANDV = r"land\w*|arriv\w*|hits?|hitting|reach\w*|get\s+there|be\s+there|there|finish\w*|complet\w*|done|ready"
_QEND = r"(?=\s*(?:\?|$|if\b))"
# "when do I send?" asks for the send time: the normal direction.
SEND_QUESTION_RES = [
    re.compile(rf"\b(?:when|what\s+time)\s+(?:{_AUX})\b(?:\s+(?!(?:{_LANDV}|if)\b)[\w']+){{0,4}}?\s+(?:{_DEPART})\b"),
    re.compile(rf"\b(?:when|what\s+time)(?:\s+(?!(?:{_LANDV}|if)\b)[\w']+){{0,3}}?\s+(?:{_DEPART})\b{_QEND}"),
    re.compile(
        rf"\b(?:{_DEPART})\b(?:\s+(?!(?:{_LANDV}|so|to)\b)[\w']+){{0,3}}?\s+(?:at\s+)?"
        r"(?:what\s+time\b|when(?=\s*(?:\?|$|[,.;!\n])))"
    ),
    re.compile(r"\b(?:sen[dt]\w*|start\w*)(?:\s+times?|\s+at)?\s*\?"),
    re.compile(r"\b(?:what'?s|whats|need|give\s+me|calc\w*|get|tell\s+me)\s+(?:the\s+|my\s+|our\s+)?(?:send|start|sending)\s+times?\b"),
]
# "when does it land?" means the time given is the send time: work forwards.
LAND_QUESTION_RES = [
    re.compile(
        r"\b(?:give\s+me|what'?s|whats|what\s+is|calc\w*|tell\s+me|get)\s+(?:the\s+|my\s+|our\s+)?"
        r"(?:landing|arrival|finish|eta)(?:\s+times?)?(?:\s*\?)?"
    ),
    # "need the landing time?" asks; "need arrival 19:04:59" says when it must land
    re.compile(
        r"\bneed\s+(?:the\s+|my\s+)?(?:landing|arrival|finish|eta)(?:\s+times?)?(?:\s*\?)?"
        r"(?!\s*(?:[:=]|at|of|is|to\s+be|please|pls)?\s*\d)"
    ),
    re.compile(r"\bwhat\s+will\s+(?:the|my)\s+(?:landing|arrival|eta|finish)(?:\s+time)?\s+be\b"),
    re.compile(
        rf"\b(?:when|what\s+time)\s+(?!to\b)(?:{_AUX})\b(?:\s+(?!(?:{_DEPART}|if|so|to)\b)[\w']+){{0,6}}?\s+(?:{_LANDV})\b"
    ),
    # "when to land?" is a question, but in "when to hit 19:04:59" the verb labels that time
    re.compile(rf"\b(?:when|what\s+time)\s+to\s+(?:{_LANDV})\b(?!\s*(?:at\s+)?\d)"),
    # "when lands?", "when done", "when land 15:58:51 ..." (no subject: a question)
    re.compile(rf"\bwhen\s+(?:{_LANDV})\b(?=\s*(?:\?|$|if\b|[,.;!\n]))"),
    re.compile(rf"^\s*(?:when|what\s+time)\s+(?:{_LANDV})\b"),
    # "what time it lands?" (with a subject: only with a question mark or "if ...")
    re.compile(rf"\b(?:when|what\s+time)(?:\s+(?!(?:{_DEPART}|if|so|to)\b)[\w']+){{1,3}}?\s+(?:{_LANDV})\b(?=\s*(?:\?|if\b))"),
    re.compile(r"^\s*(?:landing|land|arrival|arrive|eta|finish)\s+(?:time\s+)?(?:when|what\s+time)\b"),  # "landing when 15:58:51"
    re.compile(  # "lands when?", "arrive what time?" (not "need def there when it lands")
        r"\b(?:land\w*|arriv\w*|hits?|done|finish\w*|ready)\s+(?:at\s+)?(?:when|what\s+time)(?=\s*(?:\?|$|[,.;!\n]))"
    ),
    # "eta?", "eta if i send ...", "eta calc ..." (not "eta of 19:04:59", "enemy eta - 19:04:59")
    re.compile(r"\beta\b(?=\s*(?:\?|pls\b|please\b|$|[,.;!\n]|calc\w*|if\b|for\s+(?:everyone|all|us|me|my|our)\b))"),
    re.compile(r"\b(?:arrival|landing|land|finish|finishing|eta)(?:\s+times?)?\s*(?:\?|pls\b|please\b)"),
    re.compile(r"\b(?:land\w*|arriv\w*|done|finish\w*)\s*\?"),
    # "landing time for 15:58:51" (not "landing time for the nuke is 19:04:59")
    re.compile(
        r"(?:^\s*|\b(?:what'?s|whats|what\s+is|calc\w*|give\s+me|get|tell\s+me)\s+(?:the\s+|my\s+)?)"
        r"(?:landing|arrival|finish|eta|time\s+of\s+arrival)(?:\s+times?)?\s+for(?=\s+(?:my\s+|a\s+|the\s+)?(?:send\s+(?:at\s+)?)?\d)"
    ),
]
# "what time it lands" at the end of the message: a question only after "i send ..." ("if i send 15:58:51 tt 3:06:08
# when it lands"), not in "need def there when it lands"
_SEND_WITH_SUBJECT_RE = re.compile(r"\b(?:if\s+(?:i|we)|i|we|i'll|ill|we'll|will)\s+send\b(?!\s+(?:it|def|troops)?\s*(?:to\s+)?land)")
_LAND_QUESTION_AT_END_RE = re.compile(
    rf"\b(?:when|what\s+time)(?:\s+(?!(?:{_DEPART}|if|so|to)\b)[\w']+){{1,3}}?\s+(?:{_LANDV})\b(?=\s*(?:[.!]+\s*)?$)"
)
_COPULA_BEFORE_RE = re.compile(r"(?:\bis|\bwas|=|\bthat'?s|\bthats)(?:\s+[\w']+){0,2}\s*$")

MENTION_RE = re.compile(r"<[@#][!&]?\d+>")
_NOT_NAME = (
    r"(?!(?i:sent|send\w*|left|went|gone|out|travel\w*|tt|return\w*|ret|eta|at|my|his|def|start\w*|leav\w*|departed"
    r"|launched|fired|clicked|land\w*|arriv\w*)\b)"
)
FROM_NAME_RE = re.compile(rf"\b(?:from|at|in)[ \t]+{_NOT_NAME}[A-Z][\w'-]*(?:[ \t]+{_NOT_NAME}[A-Z][\w'-]*){{0,2}}(?![\w:])")
AMPM_RE = re.compile(r"^\s*(?:am|pm|a\.m\.|p\.m\.)(?![a-z])", re.IGNORECASE)
_NOT_LETTER = r"(?![^\W\d_])"
# words that count things: a number before them isn't part of a time ("19:04:59, 3 waves", "x4 chiefs")
_COUNT_NOUNS = (
    r"waves?|nukes?|vills?|villages?|more|chiefs?|senators?|chieftains?|nomarchs?|catas?|catapults?|rams?|attacks?"
    r"|atks?|hits?|fakes?|reals?|cleaners?|hammers?|anvils?|troops?|players?|accounts?|guys|people|of|k|units?"
    r"|scouts?|lvls?|levels?|phalanx\w*|swords\w*|clubs?|spears?|axes?|legios?|praes?|imps?|tks?|eis?|ecs?"
    r"|cats?|heroe?s?|others?|teammates?|mates?|armies|army|stacks?|fields?|tiles?|squares?|decoys?|sends?|rows?"
)
_UNIT = r"s|sec|secs|seconds?|sek|sekund\w*|m|min|mins|mns?|minutes?|minut|minuter|h|hrs?|hours?"
_UNIT_WORDS = r"secs?|seconds?|sek|sekund\w*|mins?|minutes?|minut|minuter|hrs?|hours?"
_NUM_WORDS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "eleven": 11, "twelve": 12,
}
_NUM_WORD = "|".join(sorted(_NUM_WORDS, key=len, reverse=True))
# an amount: digits or a word ("1 sec", "a sec", "four secs", "a couple of secs")
_AMOUNT = rf"(?:\d+\s*(?:{_UNIT})|(?:{_NUM_WORD}|the|1st|few|couple|a\s+few|a\s+couple(?:\s+of)?)\s+(?:{_UNIT_WORDS}))"
_RELATION = (
    r"after|before|behind|past|later|earlier|early|late|ahead|prior|efter|innan|f\N{LATIN SMALL LETTER O WITH DIAERESIS}re"
    r"|b4|bfr|bf|befor|befre|aftr|afer|afta|l8r|l8ter|sooner|more|extra|less|apart|gap|delay|spacing|between"
)
# Swedish amounts too, for offsets only ("+ en sekund", "ett par sek")
_OFF_NUM_WORD = _NUM_WORD + "|en|ett|tv\N{LATIN SMALL LETTER A WITH RING ABOVE}|tva|tre|fyra|fem"
_OFF_AMOUNT = (
    rf"(?:\d+\s*(?:{_UNIT})|(?:{_OFF_NUM_WORD}|the|1st|few|couple|a\s+few|a\s+couple(?:\s+of)?|ett\s+par)"
    rf"\s+(?:{_UNIT_WORDS}))"
)
OFFSET_RE = re.compile(
    rf"\b{_OFF_AMOUNT}\s+(?:{_RELATION})\b"
    rf"|\b(?:plus|minus|less|add|subtract)\s+(?:\d{{1,2}}|{_NUM_WORD})\b(?!:)"
    rf"|(?<![\w:])[+-]\s*(?:\d+\s*(?:{_UNIT})|(?:{_OFF_NUM_WORD}|few|couple)\s+(?:{_UNIT_WORDS}))\b"
    rf"|(?<![\w:])[+-]\s*(?:one|two|three|four|five)\b(?!\s+(?:{_COUNT_NOUNS})\b)"  # "+ one"
    r"|(?<![\w:|])[+-]\d{1,2}(?![\d:|])|\(\s*[+-]\s*\d{1,2}\s*\)|\N{PLUS-MINUS SIGN}\s*\d"
    r"|\b\d+\s*(?:s|sec|secs|seconds?)\s+(?:delay|later)\b|\bnext\s+(?:sec|second)\b"
    r"|(?<![\w:.,])\d{1,2}[^\S\n]+(?:later|earlier|sooner|l8r)\b"  # "land 1 later"
    r"|\b(?:sec|secs|second|seconds|sek)\s+(?:later|after|earlier|before|b4|l8r|apart|gap|delay)\b"  # "(sec later)"
    rf"|\b(?:\d+|{_NUM_WORD})\s+(?:more|extra)\s+(?:s|sec|secs|seconds?|sek)\b"  # "one more sec"
    rf"|\b(?:gap|delay|spacing|interval|lag|spaced?(?:\s+out)?(?:\s+by)?)\s+(?:of\s+)?{_OFF_AMOUNT}"
)
# "19:04:59+1s", "19:04:59 +1", "19:04:59 - 1", "(+ 1)" right after a time (not "- 3:06:08", "- 02 2:10:15")
# words that make a number next to a time an offset ("- 1 earlier", "+ 1 tick", "and 2 secnds"), not a count
_OFF_WORDS = (
    r"earlier|later|l8r|extra|more|delay\w*|ticks?|sooner|behind|ahead|after|before|b4|early|late|prior"
    r"|sec\w*|sek\w*|scnds?|scs"
)
# troops and things a number after "+"/"-" may count ("tt 3:06:08 - 3 nukes", "+ 2 praetorians")
_TROOP_WORDS = (
    r"def\w*|deff|off\w*|nukes?|hammers?|anvils?|praet\w*|imperian\w*|equit\w*|legion\w*|druid\w*|haeduan\w*"
    r"|paladin\w*|theutat\w*|pathfinder\w*|settlers?|spear\w*|sword\w*|axe\w*|club\w*|phalanx\w*|scouts?|catas?"
    r"|cats?|rams?|chiefs?|senators?|chieftains?|nomarchs?|heroe?s?|troops?|waves?|fakes?|reals?|cleaners?|decoys?"
    r"|tks?|eis?|ecs?|eqs?|units?|vills?|villages?|players?|accounts?|guys|people|others?|mates?|teammates?|attacks?"
)
_OFFSET_AFTER_TIME_RE = re.compile(
    rf"^\s*+[(\[]?+\s*+(?:\+|-(?!\s+0\d))\s*+\d{{1,2}}(?!\d|:\d|\s*\d{{1,3}}:\d)(?:\s*(?:{_UNIT}))?(?![\w:|%/])"
    # not "- 3 nukes", "+ 2 fakes": a word after the number (other than an offset word: "- 1 earlier") is what it counts
    rf"(?![^\S\n]+(?!(?:{_UNIT}){_NOT_LETTER})"
    rf"(?!(?:{_OFF_WORDS}){_NOT_LETTER}(?![^\S\n]+(?:{_COUNT_NOUNS}|{_TROOP_WORDS}){_NOT_LETTER}))[^\W\d_]{{2,}})"
)
_CLOCK_OFFSET_AFTER_RE = re.compile(
    r"[^\S\n]*(?:(?:later|earlier|apart|prior|ahead|early|sooner|l8r|in\s+between|warning|heads?[\s-]*up|notice|reminder)\b"
    # "0:05:00 before", "1:00:00 after that", "0:05:00 before it lands" (not "3:06:08 before the train")
    r"|(?:after|before|b4|bfr|behind|between)(?=[^\S\n]*(?:$|[,.;:!?)\]\n]|(?:that|this|it|each|every|send\w*|land\w*|remind\w*"
    r"|him|them|me|you|hand|the\s+(?:first|last|send\w*|land\w*|other|previous|next|one))\b)))"
)
_CLOCK_OFFSET_BEFORE_RE = re.compile(
    r"\b(?:every|each|gap(?:\s+of)?|spacing(?:\s+of)?|interval(?:\s+of)?|spaced(?:\s+out)?(?:\s+by)?|delay(?:\s+of)?"
    r"|apart\s+by)[^\S\n]*$"
)
# a travel/build keyword glued to the time: its digits are the time's ("tt3:06:08", "tt2:30h", "travel2h30m")
_DUR_KEY = r"(?:tt|travel\w*|trvl|trav|tvl|takes?|taking|took|duration|bt|needs?|return\w*|ret|rtn)"
_GLUED_COLON_RE = re.compile(
    r"(\b\w*[^\W\d_]):(?=\d)"  # a word that ends in a letter: "Kalle:3:06:08", "cap:2h30m"
    r"|(\b\w*[A-Za-z]\w*\d):(?=\d{1,3}:\d\d:\d\d(?!\d|:\d))"  # a label before a whole H:MM:SS: "A12:3:06:08"
    rf"|(\b(?!{_DUR_KEY}\d)\w*[A-Za-z]\w*\d):(?=\d+[^\S\n]*(?:hours?|hrs?|h|minutes?|minuter|minut|mins?|mns?|m"
    r"|seconds?|sekunder|sekund|secs?|sek|s)(?![^\W\d_]))",  # a label before a unit time: "A1:2h30m", "v2:45m"
    re.IGNORECASE,
)
# "v2:30h", "cap1:30h": the label v2 and 30 hours, or v and 2:30 hours? Billy asks.
_GLUED_LABEL_H_RE = re.compile(
    rf"\b(?!{_DUR_KEY}\d)\w*[A-Za-z]\w*\d:[0-5]\d[^\S\n]*(?:hours?|hrs?|h)(?![^\W\d_])", re.IGNORECASE
)


def _glued_label_ask(x: str) -> "NotUnderstood":
    return NotUnderstood(
        f"I can't tell where the name ends and the time starts in `{x}`. Put a space between them, and write the "
        f"time as H:MM:SS (e.g. `v2 0:45:00`)."
    )


COORD_RE = re.compile(r"\(?-?\d{1,3}\s*\|\s*-?\d{1,3}\)?")
# "land before the chiefs 19:05:00": the time is the chiefs'; land a second before? ask
_RELATIONAL_RE = re.compile(r"\b(?:before|after|behind|ahead\s+of|between|b4|bfr|befor|befre|aftr)\b")
DOTTED_TIME_RE = re.compile(r"(?<![\d.])\d{1,2}\.\d{2}\.\d{2}(?![\d.])")

# --- travel/build times written with units ("2h 10m 5s", "1h20m", "90 min", "an hour 20 min", "2:30h") ---------
# One duration is its parts in strictly falling order (h > m > s, each once), joined by spaces, ", and", "and", "&",
# "n", a dot after the unit ("2 hrs. 30 mins."), or glued with ":" "." "_" ("2h:30m", "3h.6m.8s"). Days, fractions,
# two-digit decimals ("2.30h": 2:30 or 2.3 h?) and units Billy doesn't know make him ask, and so does anything
# next to a duration that isn't read as part of it.
_SP = r"[^\S\n]"  # whitespace on one line
_H_UNIT = r"hours?|hrs?|h"
_M_UNIT = r"minutes?|minuter|minut|mins?|mns?|m"
_S_UNIT = r"seconds?|sekunder|sekund|secs?|sek|s"
_NUM_PART_RE = re.compile(
    rf"(\d+(?:[.,]\d+)?){_SP}*(?:(?P<h>{_H_UNIT})|(?P<m>{_M_UNIT})|(?P<s>{_S_UNIT})){_NOT_LETTER}", re.IGNORECASE
)
_WORD_PART_RE = re.compile(
    rf"(?:(?P<tq>(?:three|3)[\s-]+quarters?\s+(?:of\s+)?(?:an?\s+)?(?:hour|hr))"
    rf"|(?P<half>(?:a\s+|one\s+)?half\s+(?:of\s+)?(?:an?\s+)?(?:hour|hr))"
    rf"|(?P<quarter>(?:a\s+|one\s+)?quarter\s+(?:of\s+)?(?:an?\s+)?(?:hour|hr))"
    rf"|(?P<nhalf>\d+|{_NUM_WORD})\s+and\s+a\s+half\s+(?:hours?|hrs?)|(?P<w>{_NUM_WORD})\s+(?:hours?|hrs?)){_NOT_LETTER}",
    re.IGNORECASE,
)
# after an hours part: "an hour and a half", "1h and half", "2 hours and a quarter"
_FRACTION_SUFFIX_RE = re.compile(
    rf"{_SP}*+,?+{_SP}*+and{_SP}+(?:a{_SP}+)?(?P<f>half|quarter|three[\s-]+quarters?){_NOT_LETTER}"
    rf"(?!{_SP}+(?:of{_SP}+)?(?:an?{_SP}+)?(?:hour|hr|min))",
    re.IGNORECASE,
)
# between two parts of one duration: (kind, regex). A "comma" join can also be a list ("1h, 45m, 30m").
_PART_SEPS = [
    ("comma", re.compile(rf"{_SP}*,{_SP}*(?:and{_SP}+)?", re.IGNORECASE)),
    ("and", re.compile(rf"{_SP}*&{_SP}*|{_SP}+(?:and|och|og|und|et)(?:{_SP}+|(?=\d))|{_SP}+n{_SP}+", re.IGNORECASE)),
    ("dot", re.compile(rf"\.{_SP}+")),
    ("space", re.compile(rf"{_SP}+")),
    ("glued", re.compile(r"[:._]?")),
]
_DAY_PART_RE = re.compile(
    rf"(?<![\w.,:/])(?:\d+{_SP}*(?:d|days?|dag|dagar|dygn)|(?:a|one){_SP}+days?){_NOT_LETTER}", re.IGNORECASE
)
_FRACTION_RE = re.compile(rf"(?<![\w.])\d+{_SP}*/{_SP}*\d+{_SP}*(?:{_UNIT}){_NOT_LETTER}", re.IGNORECASE)
# hour markers Billy doesn't know, after a number or an H:MM ("2 hous 30 min", "3:06 hs", "3:06 (h)", "1t 7m")
_HOURISH = (
    r"hs|hh|hrss|hrz|hor|hors|hou(?!rs?\b)\w*|huors?|huor|hurs|t|tim|timme|timmar|timmer|timer|std|stunde?n?"
    r"|uur|heures?|horas?|ore|godz\w*|hod(?:in\w*|iny)?"
)
# after an H:MM also: any h-word that isn't an everyday English word ("3:06 hrsss", "3:06 horus", "3:06 (hours)"), the
# keys next to h ("3:06 jrs"), and hour words in other languages ("3:06u", "3:06 saat", "3:06 \N{CYRILLIC SMALL LETTER CHE}")
_H_WORD = (
    r"h(?!(?:is|e|er|ers|im|it|its|itting|ome|omes|ammer\w*|ero\w*|ere|ey|i|ello|elp|ow|ave|as|ad|aha\w*|eavy|alf|uge"
    r"|q|ope|ard|old|em|emma|ej|uh|mm+)\b)[^\W\d_]*"
    r"|[jgyb]rs|jours?|u(?![^\S\n]+[^\W\d_])|saat|\N{LATIN SMALL LETTER O WITH ACUTE}ra|tunnit?|tuntia|klst|"
    "\N{CYRILLIC SMALL LETTER CHE}[^\\W\\d_]*"
)
_HOURISH_AFTER_RE = re.compile(
    rf"^{_SP}*(?:[(\[{{]{_SP}*(?:in{_SP}+)?(?:{_H_WORD}|{_HOURISH}|hh?{_SP}*:{_SP}*mm?)\.?{_SP}*[)\]}}]"
    rf"|(?:in{_SP}+)?(?:{_H_WORD}|{_HOURISH}){_NOT_LETTER})",
    re.IGNORECASE,
)


def _hour_word(word: str) -> bool:
    """After an H:MM, is this h-word an hours marker ("hs", "hrsss", "horus", "houre"), or chat ("hf", "hurry", "hehe")?"""
    w = word.lower()
    if not w.startswith("h") or re.fullmatch(_HOURISH, w):
        return True  # "u", "saat", "std", "hs", "hors": a foreign or known misspelled hour word
    return w == "h" or w.startswith(("hr", "hou", "hh")) or min(_edits(w, u) for u in ("hours", "hour", "hrs")) <= 1


_HOURISH_BEFORE_RE = re.compile(
    rf"(?<![\w.,:/])(?:\d+(?:[.,]\d+)?{_SP}*|(?:{_NUM_WORD}){_SP}+)(?:{_HOURISH}){_NOT_LETTER}\.?{_SP}*(?:,|&|and|n)?{_SP}*$",
    re.IGNORECASE
)
# a number and a word Billy doesn't know right before a unit duration ("2 hiurs 30 min", "2u 30m", "1hand 5m"): the
# word may be a misspelled unit, so the number may be part of the time
_WORD_BEFORE_UNIT_RE = re.compile(
    rf"(?<![\w.,:/'])(?:\d+(?:[.,]\d+)?{_SP}*|(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve){_SP}+)"
    rf"([^\W\d_]+)\.?{_SP}*(?:,|&|and|n|\+)?{_SP}*$",
    re.IGNORECASE,
)
# "less than an hour", "under 2h", "over 3h", "at least 2h": not exact
_VAGUE_BEFORE_UNIT_RE = re.compile(
    r"(?:\b(?:(?:less|more|fewer)\s+than|under|over|at\s+least|at\s+most|up\s+to|almost|nearly|max|min|minimum|maximum)"
    r"|(?<![\w.,:/'])\d+(?:[.,]\d+)?(?:\s*(?:or|to)|[-\N{EN DASH}])|\b(?:one|two|three|four|five|six|seven|eight|nine|ten)\s+(?:or|to))"
    r"\s*$"
)
_NUMBER_WORDS = (
    r"one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen"
    r"|eighteen|nineteen|twenty|thirty|forty|fourty|fifty|sixty"
)
# what may sit between a time and a number that belongs to it: whitespace and ONE joiner
_NET_JOIN_RE = re.compile(
    rf"{_SP}*(?:(?:[:.,;/|_'\"\N{{PRIME}}\N{{DOUBLE PRIME}}+&*-]{{1,2}}|(?:and|n|with|plus|minus|x|och|og|und|et)"
    rf"{_NOT_LETTER}){_SP}*)?",
    re.IGNORECASE,
)
_NET_NUM_RE = re.compile(
    rf"(?<!\d)\d+(?:[.,]\d+)?(?!\d)"
    rf"|\b(?:{_NUM_WORD}|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty"
    rf"|couple|few)\s+(?:of\s+)?(?:{_UNIT_WORDS})\b"
    r"|\band\s+(?:a\s+)?(?:half|quarter)\b|\b(?:a\s+)?(?:half|quarter)\s+(?:of\s+)?(?:an?\s+)?(?:hours?|hrs?|minutes?|mins?)\b",
    re.IGNORECASE,
)
# a time written with wrong separators ("2;10;15", "2 10 15", "2,10,15", "2-10-15")
_BROKEN_TIME_RE = re.compile(r"(?<![\w.:,;-])\d{1,2}([;, -])\d{2}\1\d{2}(?![\w:.]|[,;]\d)")

# A countdown ("in 2:14:33", "2:14:33 left", "2:14:33 from now"): not a travel time, and not the landing clock
_COUNTDOWN_BEFORE_RE = re.compile(
    r"\b(?:in|within)(?:\s+(?:like|about|approx\w*|around|roughly|ca\.?))?\s*$|\b(?:cd|countdown|timer)\s*[:=-]?\s*$"
)
_COUNTDOWN_AFTER_RE = re.compile(
    r"^\s*+(?:(?:hours?|hrs?|h)\.?\s*+|\.\s*+)?(?:left|to\s+go|remaining|more|hrs?\.?\s+at|from\s+now|till|until|untill|til"
    r"|to\s+impact"
    r"|ago|out(?!\w)(?!\s+of\b)|(?:before|b4|bfr)\s+(?:it\s+|they\s+|the\s+\w+\s+)?(?:hits?|lands?|impacts?|arrives?))\b"
)
# ... and right after a landing/send clock ("lands 2:14:33 from now", "02:14:33 till impact")
_COUNTDOWN_AFTER_CLOCK_RE = re.compile(
    r"^\s*(?:(?:h|hrs?|hours?)\.?\s+)?(?:left|to\s+go|remaining|from\s+now|till|until|untill|til|to\s+impact"
    r"|(?:before|b4|bfr)\s+(?:it\s+|they\s+|the\s+\w+\s+)?(?:hits?|lands?|impacts?|arrives?))\b"
)
_COUNTDOWN_WORD_RE = re.compile(r"\b(?:timer|countdown|cd|clock\s+says)\b")
_LIST_CORRECTION_RE = re.compile(
    r"\s*(?:no\s+wait|wait|actually|actualy|scratch\s+that|instead|sorry|i\s+mean|edit|correction|nvm|never\s*mind|oops"
    r"|my\s+bad|or\s+rather)\b"
)
# a correction anywhere between two rows of a list ("B07 2:10:15 no wait B07 2:10:16"); not a bare "wait" or "sorry",
# which are common in remarks
_ROW_CORRECTION_RE = re.compile(
    r"\b(?:no\s+wait|wait\s+no|scratch\s+that|i\s+mean|i\s+meant|actually|actualy|nvm|never\s*mind|correction|or\s+rather"
    r"|my\s+bad|oops)\b"
)
_LABEL_BREAK_RE = re.compile(r"[,;\n]|(?<!\s)\s++(?:and|then)\s+|:(?=\s)|(?<!\b\w)(?<!\b\d\d)\.(?=\s)|\s/+\s")
# "be back in 10 min", "online in 20 min": a remark, not a list row
_REMARK_IN_RE = re.compile(
    r"\b(?:back|brb|online|on|afk|home|off|free|bed|sleep\w*|work|gone|eat\w*|later|be|been|log\w*|available|up|bbl"
    r"|out|away|that'?s|thats|which|op|ops|starts?|starting|begins?|ends?|ending|leav\w*|check\w*|dinner|lunch|food"
    r"|shower|meeting|revives?|sitter|takes?\s+over|again|answer|reply|wake\w*|shift|school|class|gym|i'?ll|ill"
    r"|gonna|remind\w*|ping)\b"
)

# --- what a timing message must not hold: other days, other time zones, corrections, sums ------------------------
# "tomorrow", "yesterday": compose() checks that the time it places is on that day (Request.day), else Billy asks
_TOMORROW_RE = re.compile(
    r"\b(?:tomorrow|tomorow|tommorow|tommorrow|tomorrows|tmrw|tmr|tmrow|tmoro|2moro|2morrow|tomoro)\b", re.IGNORECASE
)
_YESTERDAY_RE = re.compile(r"\b(?:yesterday|yesterdays|yday|ystd)\b", re.IGNORECASE)
_DAY_WORD_RE = re.compile(
    r"\b(?:next\s+week|next\s+day|day\s+after|in\s+(?:\d+|a|one|two|three|a\s+couple\s+of|a\s+few|couple|few)\s+days?"
    r"|monday|tuesday|wednesday|thursday|friday|saturday|sunday|tues|weds|thurs)\b"
)
# month names as written, nothing glued after them ("dec", "december", not "decoy", "Marcus", "maybe"); "may" only
# where it can't be the verb
_MONTHS = (
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?"
    r"|nov(?:ember)?|dec(?:ember)?"
)
_DATE_RE = re.compile(
    rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s*(?:of\s+)?(?:{_MONTHS})\.?(?![a-z])"
    rf"|\b(?:{_MONTHS})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?\b(?!:)"
    r"|\bon\s+may\s+\d|\bmay\s+\d{1,2}(?:st|nd|rd|th)\b"
    r"|\b\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?may\b(?=\s*(?:$|[,.;!\n\N{SECTION SIGN}]|at\b))"
    r"|(?<![\w.:])\d{1,2}\.\d{1,2}\.(?:\d{2,4})?(?![\w:]|\.\d)|\b\d{4}-\d{1,2}-\d{1,2}(?![\d-])"
)
# "05/12", "5.12": a date only next to a clock or after "on"/"land" (not "wave 1/4", "2/3 of my def", "10/10")
_SHORT_DATE_RE = re.compile(
    rf"(?<![\w./:|\N{{SECTION SIGN}}])(?:0\d([/.])\d{{1,2}}(?:\1\d{{2,4}})?(?![\w/|]|[:.]\d)"  # "01/12" (zero-padded: a date)
    rf"|\d{{1,2}}([/.])\d{{1,2}}(?:\2\d{{2,4}})?(?![\w/|]|[:.]\d)(?!\s+(?:of|{_COUNT_NOUNS})\b))"
)
# "on the 5th", "land 5th 19:04:59" (not "the 2nd wave", "1st 3:06:08")
_ORDINAL_DATE_RE = re.compile(
    rf"\bon\s+(?:the\s+)?\d{{1,2}}(?:st|nd|rd|th)\b(?!\s+(?:{_COUNT_NOUNS}|one|ones)\b)"
    r"|\b(?:land\w*|hits?|arriv\w*)\s+(?:the\s+)?\d{1,2}(?:st|nd|rd|th)\s+(?:at\s+)?\N{SECTION SIGN}"
)
_ZONE_RE = re.compile(
    r"\b(?:cet|cest|eet|eest|bst|gmt|utc|msk|aest|pst|pdt)\b|\b(?:gmt|utc|server|srv|st)\s*[+-]\s*\d"
    r"|\b(?:local|pc|irl|computer|phone|swedish|sweden|swe|norway|norwegian|danish|denmark"
    r"|finnish|finland|german|germany|berlin|stockholm|oslo|copenhagen|helsinki|paris|amsterdam|dutch|polish|warsaw"
    r"|europe|european|central|eastern|western|pacific|mountain|se|eu|usa|american|ny|nyc|new\s+york|east\s+coast"
    r"|west\s+coast|(?:my|our|your|ur)\s+(?:own|local))\s+time\b"
    r"|\b(?:my|our|your|ur)\s+(?:own\s+)?(?:time\s*zone|timezone|tz)\b"
    r"|\b(?:my|pc|phone|computer|own)\s+clock\b|time\.is/(?!london\b)[a-z]"
    r"|\(\s*(?:sweden|swe|se|norway|nor|no|dk|denmark|finland|fi|germany|ger|de|cet|cest|eu)\s*\)"
)
_OR_GAP_RE = re.compile(r"\s*+or\s*+", re.IGNORECASE)  # "tt 2:14:33 or 2:15:00"
_VAGUE_AFTER_TIME_RE = re.compile(
    r"^\s*(?:and|n|&|plus|\+)\s*(?:change|a\s+bit(?!\s+of)|a\s+little|something"
    r"|(?:a\s+few|few|some|a\s+couple(?:\s+of)?)\s+(?:s|secs?|seconds?|sek|m|mins?|minutes?|h|hrs?|hours?))\b"
    r"|^\s*(?:or\s+so|or\s+(?:two|three|more|less|\d)|give\s+or\s+take|-?ish)\b",
    re.IGNORECASE,
)
# right after a clock: "14:04:59 EST", "19:04:59GMT", "19:04:59z", "19:04:59 eastern", "20:04:59 (my time)", "local"
_ZONE_AFTER_TIME_RE = re.compile(
    r"^[^\S\n]*+\(?+[^\S\n]*+(?:est|edt|cdt|cst|mst|mdt|ist|wet|west|ct|et|pt|gmt|utc|z|cet|cest|eastern|pacific|central"
    r"|mountain|local|real\s+time|irl|(?:in\s+)?(?:my|our|your|ur)\s+(?:own\s+)?(?:local\s+)?time(?!\s*(?:is|=|:)?\s*\d)(?!\s+(?:from|to)\b))\b"
)
# "edit: 3:06:10", "no wait 3:06:10", "(not 3:06:07)", "(was 3:00:00)": a correction right before a time
# (it only counts when an earlier time is of the same kind: then there is something to correct)
_CORRECTION_BEFORE_RE = re.compile(
    r"(?:\b(?:edit(?:ed)?|correction|corrected|correct|no\s+wait|wait\s+no|i\s+mean|i\s+meant|meant|sorry|oops"
    r"|my\s+bad|not|instead\s+of|rather\s+than|scratch\s+that|typo|actually|actualy|nvm|never\s*mind|wait|no|nope"
    r"|should\s+be|make\s+(?:it|that)|or\s+rather|rather|update[ds]?|new\s+one)\b|\(\s*was\b)[\s:,!.-]*+"
    r"(?:(?:it'?s|its|is|the|to|my|new)\s+)*+(?:(?:tt|travel(?:\s+time)?|trvl|bt|build\s+time|land\w*|send|sent|hit)"
    r"[\s:=-]*+)?(?:(?:it'?s|its|is|the|to)\s+)?$"
)
_BETWEEN_CORRECTION_RE = re.compile(r"\s*(?:or|->|=>|\N{RIGHTWARDS ARROW}|=|instead\s+of|not|\()\s*")
# "15:58:51 + 3:06:08", "(15:58:51) + (3:06:08)", "15:58:51 + (my tt 3:06:08)", "15:58:51 plus travel 3:06:08",
# "3:06:08 (+0:00:01)". Possessive (*+, ?+): a gap that doesn't match fails at once, it can't backtrack exponentially
# through every way of splitting its runs of spaces.
_SUM_GAP_RE = re.compile(
    r"\s*+[)\]\"']?+\s*+[(\[]?+\s*+(?:(?:\+|plus|add)\s*+)++[(\[\"'~]?+\s*+"
    r"(?:(?:my|the|a|of|is|travel|time|tt|trvl|build|bt|=|:|~)\s*+(?:[)\]]\s*+)?+)*+[(\[\"'~]?+\s*+"
)
# a '+' (or "plus"/"add") between two times that isn't a plain "send + travel": Billy can't tell what it adds
_PLUS_IN_GAP_RE = re.compile(r"\+|\b(?:plus|add)\b")
# what may stand between a '+' and the times it adds: signs, brackets, and the words of a plain "send + travel"
_SUM_SIDE_RE = re.compile(r"(?:[^a-z\n]++|\b(?:my|the|a|of|is|travel|time|tt|trvl|build|bt|plus|add)\b)*+")
# what a '+' between a clock and a travel time can add up instead ("19:04:59 + 2 fakes", "def + hero")
_NOT_SUM_SIDE_RE = re.compile(rf"\d|\b(?:{_TROOP_WORDS})\b")
_MINUS_GAP_RE = re.compile(r"\s*+[(\[]?+\s*+(?:-|minus|less)\s*+[)\]]?+\s*+")
_MULTIPLY_RE = re.compile(
    rf"^{_SP}*(?:x|\*|times|multiplied{_SP}+by|divided{_SP}+by){_SP}*\d+(?:[.,]\d+)?(?![\d.,])"
    rf"(?!{_SP}*(?:{_COUNT_NOUNS}|server|srv|serv\w*|speed){_NOT_LETTER})",
    re.IGNORECASE,
)
_DIVIDE_RE = re.compile(  # "tt 9:18:24 /3" (not "main 3:06:08 / 02 2:10:15")
    rf"(?<![\w/\N{{SECTION SIGN}}])/\s*\d+(?:[.,]\d+)?"
    rf"(?![\d/:|]|{_SP}*\N{{SECTION SIGN}}|{_SP}+(?:{_COUNT_NOUNS}){_NOT_LETTER})"
)
_PERCENT_RE = re.compile(
    r"[+-]\s*\d+(?:[.,]\d+)?\s*%|\d\s*%\s*(?:faster|slower|quicker|more|less|speed\w*|boost\w*|bonus)\b"
    r"|\b(?:faster|slower|quicker)\s+by\s+\d+(?:[.,]\d+)?\s*%"
)
_SPEED_RE = re.compile(rf"\b(\d+(?:[.,]\d+)?)\s*x\b(?!\s*(?:{_COUNT_NOUNS})\b)", re.IGNORECASE)

_ARITH_ASK = "I don't add, take off or multiply times. Work it out first and give me the exact time (H:MM:SS)."
_OFFSET_ASK = "I can't add or take off seconds yet. Give me the exact second instead (`land HH:MM:SS`)."
_HIS_RE = re.compile(r"\b(?:his|her|their|enemy|enemies|he|she|they|him|them|attacker\w*)\b")
_HIS_DUR_BEFORE_RE = re.compile(
    r"\b(?:his|her|their|enemy'?s?|attacker'?s?)\s+(?:own\s+)?(?:tt|travel\w*|trvl|return\w*|ret|time|troops?|nuke|off)?"
    r"(?:\s+(?:needs?|takes?|is|=|:))?\s*$|\b(?:he|she|they)\s+(?:needs?|takes?|has|have)\s*$"
    # "his chiefs take", "His travel:", "enemy chiefs", "Enemy:", "the enemy takes", "attackers tt" (not "to his cap")
    r"|(?<!\bto\s)(?<!\bat\s)(?<!\bfrom\s)\b(?:his|her|their|enemy'?s?|enemies'?|attacker'?s?)"
    r"(?:\s+(?!(?:to|at|from|for|and|or|but|my|mine|i|me|our|we)\b)[\w']+){0,2}?"
    r"\s*(?:(?:needs?|takes?|took|travels?|tt|trvl|time|is|was|are|were)\s*)?[:=]?\s*$"
    r"|\b(?:takes?|took|needs?|needed)\s+(?:him|her|them|the\s+enemy|the\s+attacker)\s*$"  # "it took him 2:00:00"
    r"|\b(?:enemy|enemies|attacker\w*|(?<!\bto\s)(?<!\bat\s)(?<!\bfrom\s)(?:his|her|their)(?:\s+[\w']+){1,2}?)\s+"
    r"(?:is|are|was|were)\s*$"  # "enemy is 2h away" (not "my tt to his cap is 3:06:08")
    r"|\b(?:he|she|they)(?:'s|'re|\s+(?:is|are|was|were))\s*$"  # "he is 2h away"
)
# attacking troops named for the landing and again for a travel time ("his chiefs land X, chiefs take 2:00:00")
_ATTACK_NOUN_RE = re.compile(
    r"\b(?:chiefs?|senators?|chieftains?|nomarchs?|nukes?|catas?|cats|catapults?|rams?|scouts?|hammers?|cleaners?|fakes?)\b"
)
_HIS_DUR_AFTER_RE = re.compile(
    r"^\s*(?:(?:is|=)\s+)?(?:his|her|their)\b|^\s*(?:away\s+|out\s+)?(?:for|from)\s+(?:him|her|them|the\s+enemy|enemy)\b"
)
# several levels of a building: "2 levels", "two lvls", "bt 1:05:03 each", "per level"
_LEVELS_RE = re.compile(
    r"(?<![\d:.])\b(?:[2-9]\d*|1\d+|two|three|four|five|six|seven|eight|nine|ten|several|multiple|few)\s*(?:lvls?|levels?)\b"
    r"|\b(?:each(?!\s+time)|per\s+(?:lvl|level))\b"  # (not "1 level", "each time")
)
# a landing cue that reads like the incoming list: a single-digit-hour time after it may be the rally point's countdown
_INCOMING_CUE_RE = re.compile(
    r"\b(?:lands|hits|incoming\w*|incs?|eta|arrival|arrives|arr|comes|coming|impact\w*)\b"
)
# own troops that are not the ones being sent: "my scouts land 15:58:51, then I send def"
_OTHER_TROOPS_RE = re.compile(r"\b(?:scouts?|scouting|spy|spies|spying|hero|settlers?)\b")
_SEQUENCE_RE = re.compile(
    r"\b(?:then|after\s+(?:that|this|which)|afterwards?|(?:right|straight|just|directly|immediately|soon)\s+after"
    r"|once\s+(?:they|it|that|done|landed|there))\b"
)
_SEQ_SEND_RE = re.compile(
    r"\b(?:send\w*|launch\w*|dispatch\w*|fire|(?:def|deff|troops|reinf\w*|it|they)\s+(?:goes|go|leaves?|leaving))\b"
)
_MY_RE = re.compile(r"\b(?:my|mine|i|me|our|we|i'm|im|i'll|ours|own)\b")

FILLER = set(
    "a an and the is are of to from for my his her their our i we he she it its with in on by "
    "time times exactly exact need needs want send sending troops def defense defence attack off "
    "then also plus village vill billy please pls can you thanks thx ty tonight today tomorrow now "
    "morning evening night server kl gl glhf hf sharp asap cya ok kk guys bro have has got villages vills "
    "when what do does did will would they them if how tts".split()
)
# Label words that are only filler (troop words like 'off'/'def' ARE labels in a list).
_LABEL_STOP = set(FILLER) - {"def", "defense", "defence", "attack", "off", "troops"} | {"so"}
# Words that never change what a time means (used when a time's role had to be guessed).
NEUTRAL = set(
    """a an the is are was were be been am of to from for my his her their our your me i we he she it its they them us you
    with in on by at as and or then also plus so just exactly exact around about approx ok okay pls plz please billy hey
    yo can could would will should must need needs want wants i'm im i'll ill it's this that these those here there
    def deff defend defense defence defending troops troop army attack attacks atk off offs chief chiefs senator senators cata
    catas catapult catapults ram rams hero wave waves fake fakes real op ops nuke cleaner cleaners village vill villages
    cap capital main wall time times sec secs second seconds server calc calculate compute check give tell thanks thx
    ty tack my mine own all both full same enemy enemies u ur reinf reinfs reins reinforce reinforcement reinforcements
    stack stacks hammer anvil scout scouts scouting settlers phalanx phalanxes swords swordsmen pathfinders druids
    haeduans tts theutates legionnaires legios praetorians praes imperians equites ei eis ec ecs eq eqs clubs
    clubswingers spears spearmen axes axemen paladins tks tk catas nomarchs chieftains minus first 1st 2nd 3rd 4th next
    last again asap sharp quick quickly guys bro hi hello help lvl level kl att tonight today tomorrow morning
    evening night pls plz ok kk got gl glhf""".split()
)
_KIND_WORDS = {
    "follow": {"follow", "home", "back", "return", "returns", "returning", "his", "him", "troops"},
    "build": {"palace", "residence", "resi", "build", "building", "construct", "upgrade", "wonder", "ww", "treasury",
              "castle", "queue", "queued", "bt"},
}
_WORD_RE = re.compile(r"(?<![\w'])[a-z][\w'-]*")


@dataclass
class _Cue:
    spec: _Spec
    start: int
    end: int

    @property
    def role(self) -> str:
        return self.spec.role


@dataclass(eq=False)  # compared by identity: tokens.index(t) and "t in durs" mean this very time
class Token:
    text: str
    start: int
    end: int
    hours: int
    has_seconds: bool
    role: str | None = None
    cue: _Cue | None = None
    low_conf: bool = False  # role came only from a weak 'at'/'for'
    conflict: bool = False
    label: str = ""
    unit: bool = False  # written with units ("2h 10m", "2:30h"): always a travel/build time
    ranks: frozenset = frozenset()  # a unit duration's parts: 2 = hours, 1 = minutes, 0 = seconds
    joins: tuple = ()  # how its parts were joined: "comma", "and", "space", "glued"

    @property
    def can_be_clock(self) -> bool:
        return self.has_seconds and self.hours <= 23

    @property
    def looks_like_clock(self) -> bool:
        """Two-digit hours (19:04:59, 03:06:08) read like a clock; 3:06:08 reads like a travel time."""
        return self.can_be_clock and len(self.text.split(":")[0]) == 2


@dataclass
class Request:
    kind: str  # "send" | "build" | "follow"
    target: str = ""  # landing / finish / his hit (clock); empty when `sent` is given
    durations: list[tuple[str, str]] = field(default_factory=list)  # (label, duration)
    his_return: str = ""
    note: str = ""
    sent: str = ""  # a given send / build start time: work FORWARDS to the landing / finish
    sent_past: bool = False  # said in the past tense ("sent at", "left"): it already happened
    day: str = ""  # "tomorrow"/"yesterday": the message says so, and compose() asks unless it places the time on that day

    @property
    def forward(self) -> bool:
        return bool(self.sent)


class NotUnderstood(ValueError):
    """Billy asks instead of answering. rescuable: the ask is only about which time is which (the direction, or
    which time is the landing time), so the message itself may hold the answer. Asks about something missing or
    unclear in the message (no seconds, a countdown, HIS times, "a second after") are not: no reading of the
    roles can fix those, so router.prepare() never lets the AI answer them."""

    def __init__(self, message: str = "", *, rescuable: bool = False) -> None:
        super().__init__(message)
        self.rescuable = rescuable


# --------------------------------------------------------------------------------------------
def has_time(text: str) -> bool:
    """Does the message contain a time (also a dotted one, so Billy can ask for colons)?"""
    return bool(TIME_RE.search(text) or DOTTED_TIME_RE.search(text))


def _blank(text: str, start: int, end: int) -> str:
    return text[:start] + " " * (end - start) + text[end:]


def _mask_questions(low: str, regexes: list[re.Pattern]) -> tuple[str, bool]:
    found = False
    for rx in regexes:
        for m in list(rx.finditer(low)):
            if _COPULA_BEFORE_RE.search(low[: m.start()]):
                continue  # "15:58:51 is when I sent it" is a statement, not a question
            found = True
            low = _blank(low, m.start(), m.end())
    return low, found


def _cues(low: str, follow: bool) -> list[_Cue]:
    specs = _SPECS + (_FOLLOW_SPECS if follow else [])
    return [_Cue(s, m.start(), m.end()) for s in specs for m in s.rx.finditer(low)]


def _adjacent(cue: _Cue, low: str, token_start: int) -> bool:
    between = low[cue.end:token_start]
    if cue.spec.adj == "tight":
        return _TIGHT_FILL_RE.fullmatch(between) is not None
    if cue.spec.adj == "near":
        colon = re.match(r"\s*:", between)
        skip = frozenset({cue.end + colon.end() - 1}) if colon else frozenset()
        return (
            not [b for b in _breaks(low, cue.end, token_start) if b.start() not in skip]
            and len(re.findall(r"[\w'-]+", between)) <= 3
        )
    return True


def _pick_prefix(cues: list[_Cue], low: str, token: Token) -> _Cue | None:
    best = None
    for c in cues:
        if not c.spec.pre or not _adjacent(c, low, token.start):
            continue
        if (c.spec.bare or c.spec.noun) and not token.looks_like_clock:
            continue  # a send word belongs to the clock before it; "nuke 3:12:44" is a list label
        if c.spec.noun and re.search(
            rf"(?<!\w)(?:{_SEND_WORDS})\s+(?!(?:me|us|you|him|her)\b)(?:[\w']+\s+){{0,3}}$", low[max(0, c.start - 40):c.start]
        ):
            continue  # "fired chiefs 16:02:30": the send verb decides
        key = (c.end, -c.start)
        if best is None or key > best[0]:
            best = (key, c)
    return best[1] if best else None


def _pick_postfix(cues: list[_Cue], low: str, token: Token, region_end: int) -> _Cue | None:
    region = low[token.end:region_end]
    for rx, role in ((_POSTFIX_SEND_RE, "send"), (_POSTFIX_TARGET_RE, "target")):
        if role == "target" and not token.looks_like_clock:
            continue
        m = rx.match(region)
        if m:
            return _Cue(_Spec(role, rx, adj="any"), token.end + m.start(), token.end + m.end())
    best = None
    for c in cues:
        if not c.spec.post or (c.role == "target" and not token.looks_like_clock):
            continue
        if re.match(r"\s*(?:times?\s*)?:", low[c.end:]):
            continue  # "tt: north 1:00:00", "travels: Lund ..."
        key = (c.start, -c.end)
        if best is None or key < best[0]:
            best = (key, c)
    return best[1] if best else None


def _combine(t: Token, pre: _Cue | None, post: _Cue | None, low: str = "") -> None:
    if pre is None and post is None:
        return
    if pre is None or post is None or pre.role == post.role:
        c = pre or post
    elif pre.role == "maybe_send" and post.role in ("target", "send"):
        c = post  # "send def for the 19:04:59 hit"
    elif pre.role == "target" and pre.spec.weak and post.role == "send":
        c = post  # "at 15:58:51 I sent def", "landing time for 15:58:51 send"
    elif pre.role == "duration" and post.role == "send" and not t.looks_like_clock and not pre.spec.weak:
        c = pre  # "tt 2:14:33 send 300 praets": the travel word before it decides
    elif pre.role == "duration" and post.role == "return":
        c = post  # "he needs 9:05 to get back"
    elif pre.role == "duration" and post.role == "target" and (
        not t.looks_like_clock or re.search(r"\b(?:get|be)\s+there\b|\barriv", low[post.start:post.end])
    ):
        c = pre  # "my def takes 3:06:08 to get there", "needs 03:12:45 to get there"
    else:
        t.conflict = True
        c = pre
    t.role, t.cue = c.role, c


def _breaks(low: str, a: int, z: int, keyword_ends: frozenset = frozenset()) -> list[re.Match]:
    """Clause breaks inside low[a:z]. (Searched up to z + 1: with an endpos of z, '$' would
    match at z and make the ':' in "tt:3:06:08" a break.) A ':' right after a keyword is a
    label colon ("Landing: 19:04:59"), not a break."""
    found = []
    for m in _BREAK_RE.finditer(low, a, z + 1):
        if m.end() > z:
            break  # the matches come in order: none after this one ends inside low[a:z]
        if not (
            (m.group(0) == ":" and (m.start() in keyword_ends or m.end() in keyword_ends)
             or m.group(0).strip() in ("-", "\N{EN DASH}") and m.start() in keyword_ends)  # "Travel - 2:14:33"
            and re.match(r"\s*\d{1,3}:\d\d", low[m.end():m.end() + 20])
        ):
            found.append(m)
    return found


def _clause_start(low: str, pos: int) -> int:
    """Start of the clause that `pos` is in. A clause that is only ', at' joins the one before."""
    breaks = [m.end() for m in _breaks(low, 0, pos)]
    start = breaks[-1] if breaks else 0
    if not low[start:pos].strip() and breaks:
        start = breaks[-2] if len(breaks) > 1 else 0
    return start


def _resolve_at(t: Token, low: str) -> None:
    """A weak 'at' right before a time: a send word earlier in the clause can make it a send time."""
    cue = t.cue
    clause = low[_clause_start(low, cue.start):cue.start]
    clause = re.sub(r"\b(?:that|which|what|who)\s+(?:was|were|is|are|got)\s+[\w']+", lambda m: " " * len(m.group(0)), clause)
    if re.search(rf"\b(?:{TARGET_WORDS})\b", clause):
        return  # "def must land at 19:04:59"
    sends = list(re.finditer(rf"(?<!\w)(?:{_SEND_WORDS})(?!\w)", clause))
    if not sends:
        t.low_conf = True  # only 'at' / 'for' says this is the landing
        return
    s = sends[-1]
    between = clause[s.end():]
    if re.search(rf"\b(?:to|so|for)\b.*\b(?:{_LANDING})\b", between):
        return  # "send def to land at 19:04:59"
    if re.search(rf"\b(?:{_ATTACK_NOUNS})\b", between):
        return  # "send def against the attack at 19:04:59": the attack's time
    past = re.fullmatch(rf"(?:{_PAST}|departure)", s.group(0)) is not None
    t.role = "send" if past else "maybe_send"


def _label(segment: str, full: bool = False) -> str:
    """The village/player label in a list row's text. `full` keeps troop words next to a place
    ("nuke A12"), used when the short labels of two rows would be the same."""
    numbered = re.match(r"^\s*(\d{1,2}|[A-Za-z])[).](?=\s)", segment)
    if numbered and re.search(r"[A-Za-z]{2}|\d", segment[numbered.end():]):
        segment = segment[numbered.end():]  # "1) A12", "2. B07": list numbering; "01. 0:30:00" keeps "01"
    segment = re.sub(r"\b\d+\s+(?:def\s+|off\s+)?(?:vills?|villages?)\b", " ", segment)  # "from 3 vills": a count
    words = re.findall(r"<@!?\d+>|\(?-?\d{1,3}\s*\|\s*-?\d{1,3}\)?|[\w'.-]+", segment)
    mentions = [w for w in words if w.startswith("<@")]
    kept = []
    for w in words:
        if w.startswith("<@"):
            continue
        if "|" in w:
            kept.append(re.sub(r"\s+", "", w))
            continue
        lw = w.lower().strip(".-'")
        if not lw or not re.search(r"\w", lw):
            continue
        if any(s.rx.fullmatch(lw) for s in _SPECS if not s.noun):
            continue
        if lw in _LABEL_STOP and not (len(w) == 1 and w.isupper() and w != "I"):
            continue
        kept.append(w.strip(".-'"))
    place = re.search(
        r"\b(?:at|from|in)\s+(?:(?:my|the|our|his|their)\s+)?([\w'-]*[A-Za-z0-9][\w'-]*(?:\s+[A-Z][\w'-]*)?)", segment
    )
    if place and not full:
        kept = place.group(1).split()  # "def at A12" -> "A12"
    kept = mentions + kept  # "<@Kvis> 3:06:08": the row is that player's
    if 0 < len(kept) <= 4:
        return " ".join(kept)
    return ""


def _direction_ask(x: str, building: bool) -> NotUnderstood:
    if building:
        return NotUnderstood(
            f"Is `{x}` when you start building, or when it must finish? "
            f"Write `start at {x}` or `finish {x}` and I'll get it right.", rescuable=True,
        )
    return NotUnderstood(
        f"Is `{x}` when you send, or when it must land? Write `sent at {x}` or `land {x}` and I'll get it right.",
        rescuable=True,
    )


# --------------------------------------------------------------------------------------------
@dataclass
class _Scan:
    """A message read as far as its times: what time_tokens() and understand() both start from."""

    text: str  # after the "Kalle:3:06:08" colon substitution (same length as the message)
    raw_low: str
    low: str  # lowercased, with mentions, place names, questions and coordinates blanked
    kind_low: str  # lowercased, mentions and place names blanked (questions kept)
    asks_landing: bool  # "when does it land?": the given clock is the send time
    mention_spans: list[tuple[int, int]]
    name_spans: list[tuple[int, int]]  # place names and coordinates: labels, not keywords
    tokens: list[Token]
    skipped_in: list[tuple[int, int, bool]] = field(default_factory=list)  # "in 45m": (start, end, remark?)


def time_tokens(text: str) -> tuple[str, list[Token]]:
    """The message's times, found exactly as understand() finds them, before any of them gets a role.

    Returns the normalised text (the "Kalle:3:06:08" colon written as a space, so the positions are the
    message's own) and the time tokens in order. Raises NotUnderstood for the problems with how times are
    WRITTEN (no times, dotted times, unreadable digit:digit text, am/pm, "+1s" offsets, unit durations that
    aren't whole seconds): those are asks that no reading of the words can fix.
    """
    scan = _scan(text)
    return scan.text, scan.tokens


_DASHES = "\N{HYPHEN}\N{NON-BREAKING HYPHEN}\N{FIGURE DASH}\N{EN DASH}\N{EM DASH}\N{HORIZONTAL BAR}\N{MINUS SIGN}" \
    "\N{SMALL HYPHEN-MINUS}\N{FULLWIDTH HYPHEN-MINUS}"
_PLUSES = "\N{FULLWIDTH PLUS SIGN}\N{HEAVY PLUS SIGN}\N{SMALL PLUS SIGN}"
_SIGNS = str.maketrans({**{c: "-" for c in _DASHES}, **{c: "+" for c in _PLUSES}, "\N{MULTIPLICATION SIGN}": "x"})
# Discord markup around (or inside) times: blanked, so "**2h 30m**", "_2h 30m_", "`2h 30m`" and "||2h 30m||" read
# exactly like "2h 30m". (k, regex): k characters at each end of a match are markup.
_MARKUP_PAIRS = [
    (2, re.compile(r"\|\|(?=\S)[^\n]*?(?<=\S)\|\|")),
    (3, re.compile(r"(?<!\*)\*\*\*(?=[^\s*])[^\n]*?(?<=[^\s*])\*\*\*(?!\*)")),
    (2, re.compile(r"\*\*(?=\S)[^\n]*?(?<=\S)\*\*")),
    (1, re.compile(r"(?<![*\w])\*(?=[^\s*])[^*\n]*?(?<=[^\s*])\*(?![*\w])")),
    (2, re.compile(r"(?<!\w)__(?=\S)[^\n]*?(?<=\S)__(?!\w)")),
    (1, re.compile(r"(?<!\w)_(?=[^\s_])[^_\n]*?(?<=[^\s_])_(?!\w)")),
]


def _normalize(text: str) -> str:
    """The message as the tokenizer reads it, the same length (so every position is the message's own): Discord
    markup blanked, phone dashes and pluses written as - and +. Struck-out times (~~3:06:07~~) are a correction."""
    text = text.translate(_SIGNS)
    # invisible format characters (Travian wraps copied coordinates in U+202D ... U+202C): spaces, same length
    text = re.sub("[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]", " ", text)
    for m in re.finditer(r"~~(.+?)~~", text, re.DOTALL):
        if re.search(r"\d", m.group(1)):
            raise NotUnderstood(
                f"I see a struck-out time (`{m.group(1).strip()}`), and I can't tell which time counts. Edit your message "
                "so it only has the right times, and I'll update my answer."
            )
        text = _blank(text, m.start(), m.start() + 2)
        text = _blank(text, m.end() - 2, m.end())
    text = text.replace("```", "   ").replace("`", " ")
    text = re.sub(r"\\(?=[^\w\s])", " ", text)  # a Discord escape ("\+", "\*"): the character itself is meant
    for k, rx in _MARKUP_PAIRS:
        text = rx.sub(lambda m: " " * k + m.group(0)[k:-k] + " " * k, text)
    # an "_" left at a word's edge, after a digit, or between a unit and a number ("2h_30m", "3h_6m_8s"): a space.
    # Inside a name it stays ("Big_Boss", "DT_01").
    return re.sub("_", lambda m: "_" if _name_underscore(text, m.start()) else " ", text)


def _name_underscore(text: str, i: int) -> bool:
    before, after = text[i - 1:i], text[i + 1:i + 2]
    if not (before.isalpha() and after.isalnum()):
        return False
    return not (after.isdigit() and re.search(
        rf"\d{_SP}*(?:{_H_UNIT}|{_M_UNIT}|{_S_UNIT})$", text[max(0, i - 12):i], re.IGNORECASE))


@dataclass
class _Part:
    start: int
    end: int
    ranks: frozenset  # 2 = hours, 1 = minutes, 0 = seconds
    seconds: float
    decimal: str = ""  # a decimal number as written ("2.5", "2.30"), for the 2.30h check


def _part_at(text: str, pos: int) -> _Part | None:
    """One part of a unit duration starting exactly at pos: "2h", "30 min", "an hour", "half an hour"."""
    m = _NUM_PART_RE.match(text, pos)
    if m:
        num = m.group(1)
        value = Fraction(num.replace(",", "."))  # exact: 1.85 h is 6660 s, not 6660.000000000001
        rank, mult = (2, 3600) if m.group("h") else (1, 60) if m.group("m") else (0, 1)
        return _Part(pos, m.end(), frozenset({rank}), value * mult, num if re.search(r"[.,]", num) else "")
    m = _WORD_PART_RE.match(text, pos)
    if m:
        # an hour part (minutes and seconds may follow: "half an hour and 5 min" is 0:35:00)
        if m.group("tq"):
            return _Part(pos, m.end(), frozenset({2}), 2700)
        if m.group("half"):
            return _Part(pos, m.end(), frozenset({2}), 1800)
        if m.group("quarter"):
            return _Part(pos, m.end(), frozenset({2}), 900)
        if m.group("nhalf"):
            n = m.group("nhalf").lower()
            hours = int(n) if n.isdigit() else _NUM_WORDS[n]
            return _Part(pos, m.end(), frozenset({2}), hours * 3600 + 1800)
        return _Part(pos, m.end(), frozenset({2}), _NUM_WORDS[m.group("w").lower()] * 3600)
    return None


def _extend(text: str, parts: list[_Part], joins: list[str]) -> bool:
    """Add the next part of the same duration (strictly smaller units) to parts. False when there is none."""
    last = parts[-1]
    ranks = frozenset().union(*(p.ranks for p in parts))
    low = min(ranks)
    fractional = ranks == frozenset({2}) and sum(p.seconds for p in parts) % 3600 != 0  # "half an hour", "2.5h"
    if ranks == frozenset({2}) and not fractional:
        f = _FRACTION_SUFFIX_RE.match(text, last.end)
        if f:  # "an hour and a half"
            f_min = {"half": 1800, "quarter": 900}.get(f.group("f").lower(), 2700)
            parts.append(_Part(last.end, f.end(), frozenset({1}), f_min))
            joins.append("and")
            return True
        if text[last.end - 1:last.end].isalpha() and _NUM_PART_RE.match(text, last.end) is None:
            # "2h30", "2hours30": glued minutes (not "2h30m", "2h30.5", "2h30:15", "2h30mn")
            x = re.match(r"(\d{1,2})(?!\d|:\d|[.,]\d|[^\W\d_])", text[last.end:])
            if x and re.search(r"\d", text[last.start:last.end]):
                parts.append(_Part(last.end, last.end + x.end(), frozenset({1}), int(x.group(1)) * 60))
                joins.append("glued")
                return True
    for kind, sep in _PART_SEPS:
        s = sep.match(text, last.end)
        if s is None or (fractional and kind == "comma"):
            continue  # "half an hour, 45m": two times
        p = _part_at(text, s.end())
        if p is not None and fractional and kind != "and" and max(p.ranks) > 0:
            continue  # "2.5h 10s" is 2:30:10 and "half an hour and 5 min" 0:35:00, but "1.5h 30m"?
        if p is not None and max(p.ranks) < low:
            parts.append(p)
            joins.append(kind)
            return True
    return False


def _unit_token(text: str, parts: list[_Part], joins: list[str]) -> Token:
    for p in parts:
        frac = re.split(r"[.,]", p.decimal)[1] if p.decimal else ""
        if len(frac) == 2 and int(frac) >= 60 and int(frac) % 5 == 0:
            continue  # "1.75h": can't be H.MM, and exactly 1:45:00 ("1.66h" is 1:39:36 exactly, but meant as 1:40?)
        if len(frac) == 2 and int(frac) >= 60 or len(frac) > 2:
            raise _exact_ask(text[parts[0].start:parts[-1].end])
        if len(frac) > 1:  # "2.30h": 2 h 30 min (H.MM) or 2.3 hours (2:18:00)?
            x = " ".join(text[parts[0].start:parts[-1].end].split())
            whole = int(re.split(r"[.,]", p.decimal)[0])
            unit = max(p.ranks)
            as_mm = (whole * 3600 + int(frac) * 60) if unit == 2 else (whole * 60 + int(frac)) if unit == 1 else None
            if as_mm is None:
                raise _exact_ask(x)  # "12.30 s"
            if as_mm == p.seconds:
                continue  # "3.00h": the same either way
            rest = sum(q.seconds for q in parts) - p.seconds  # "3h 6.50m": both readings keep the 3 h
            as_dec = rest + p.seconds
            dec = f"`{_hms(int(as_dec))}`" if as_dec == int(as_dec) else f"about `{_hms(int(as_dec))}`"
            raise NotUnderstood(f"Is `{x}` `{_hms(int(rest + as_mm))}` or {dec}? Write it as H:MM:SS and I'll get it right.")
    for p in parts[1:]:
        if max(p.ranks) < 2 and p.seconds >= 60 ** max(p.ranks) * 60:  # "1h 90m", "3h99", "3h 66m 8s": a typo?
            raise _exact_ask(text[parts[0].start:parts[-1].end])
    total = sum(p.seconds for p in parts)
    if total != int(total):
        raise NotUnderstood(
            f"I can't read `{text[parts[0].start:parts[-1].end].strip()}` exactly. Write it as H:MM:SS, e.g. `2:30:00`."
        )
    total = int(total)
    t = Token(f"{total // 3600}:{total % 3600 // 60:02d}:{total % 60:02d}", parts[0].start, parts[-1].end,
              total // 3600, True)
    t.unit = True
    t.ranks = frozenset().union(*(p.ranks for p in parts))
    t.joins = tuple(joins)
    return t


def _hms(seconds: int) -> str:
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def _offset_ask(low: str, at: int) -> NotUnderstood:
    """The offset ask; for a reminder lead in a timing question ("... tt 2:14:33 remind me 5 min before") it says how
    to get the reminder instead."""
    if re.search(r"\b(?:remind\w*(?:\s+(?:me|us|him|her|them|@\S+))?|(?:ping|alert|warn|notify|wake)\s+(?:me|us|him|her|them|@\S+))"
                 r"\s*(?:about\s+it\s+)?$", low[max(0, at - 40):at]):
        return NotUnderstood(
            "I can't set a reminder in the same message as the times. Ask me the times first, then react \N{ALARM CLOCK} "
            "to my answer or reply `billy remind me 5 min before`."
        )
    return NotUnderstood(_OFFSET_ASK)


def _exact_ask(snippet: str) -> NotUnderstood:
    return NotUnderstood(f"I can't read `{' '.join(snippet.split())}` exactly. Write it as H:MM:SS, e.g. `2:30:00`.")


def _several_ask(snippet: str) -> NotUnderstood:
    return NotUnderstood(
        f"Is `{' '.join(snippet.split())}` one travel/build time or several? Write each one as H:MM:SS "
        f"(e.g. `1:45:00`), with a village name before it if there are several."
    )


# says the durations are several ("tts 2h, 30m", "both vills: 1h and 30m", "1h, 30m each")
_PLURAL_CUE_RE = re.compile(
    r"\b(?:tts|travel\s+times|build\s+times|both|each|respectively|resp|vills|villages"
    r"|(?:2|two|3|three|4|four|5|five)\s+(?:vills?|villages?|accounts?|players?|waves?|nukes?))\b"
)


def _check_unit_neighbours(text: str, kind_low: str, tokens: list[Token]) -> None:
    """Two durations next to each other (nothing but spaces, punctuation, filler or a joiner word between): parts
    that were split by a list-like separator ("2h; 30m", "2h - 30m", "1h an 5m"), written out of order ("30m 2h"), a
    merged duration that might be two rows ("1h 45m 30m", "1h, 45m, 30m", "2h & 45m & 30m", "tts 2h, 30m"), a part
    repeated ("1h 30m and 10m"), or a half-typed time next to a whole one ("3:06 3:06:08"). Billy can't tell: he asks."""
    units = [t for t in tokens if t.unit]
    if any("comma" in t.joins for t in units) and len(units) > 1:
        t = next(t for t in units if "comma" in t.joins)
        raise _several_ask(text[t.start:t.end])
    plural = _PLURAL_CUE_RE.search(kind_low)

    def plural_near(t: Token) -> bool:  # "tts 2h, 30m", "my two vills: 2h, 45m", "1h, 30m each" (not "4 waves land X, tt ...")
        brk = _BREAK_RE.search(kind_low, t.end)
        return bool(_PLURAL_CUE_RE.search(kind_low, _clause_start(kind_low, t.start), t.start)
                    or _PLURAL_CUE_RE.search(kind_low, t.end, brk.start() if brk else len(kind_low)))

    for t in units:
        if plural and {"comma", "and"} & set(t.joins) and plural_near(t):
            raise _several_ask(text[t.start:t.end])  # "my two vills: 2h, 45m"
        if "dot" in t.joins and re.match(rf"{_SP}*(?:for|(?:{_TROOP_WORDS}))\b", text[t.end:t.end + 30].lower()):
            # "the off takes 3h. 30m for the scouts": a sentence break? (not "2 hrs. 30 mins pls", "2 hr. 30 min from cap")
            raise _several_ask(text[t.start:t.end])
    for a, b in zip(tokens, tokens[1:]):
        gap = text[a.end:b.start]
        if (not a.looks_like_clock and not b.looks_like_clock and re.fullmatch(r"\s+", gap)
                and (a.unit or not a.has_seconds) != (b.unit or not b.has_seconds)
                and all(t.unit or t.has_seconds or len(t.text.split(":")[0]) == 1 for t in (a, b))):
            raise _several_ask(text[a.start:b.end])  # "travel 3:06 3:06:08", "travel 1h 3:06:08"
        if not (a.unit and b.unit):
            continue
        g = re.sub(r"\b(?:and|n|with|plus|minus|och|og|und|et|x)\b", " ", gap.lower())
        words = re.findall(r"[^\W\d_]+", g)
        if [w for w in words if w not in _LABEL_STOP] or re.search(r"\d", g):
            continue  # a label or other words between: a list
        snippet = text[a.start:b.end]
        if max(b.ranks) < min(a.ranks) or max(a.ranks) < min(b.ranks):
            raise _several_ask(snippet)  # "2h; 30m", "2h - 30m", "30m 2h", "1h an 5m" (not "1h45m10s / 45m")
        joiner = not words and re.fullmatch(r"\s*(?:,|&|\+|and|n)?\s*", gap, re.IGNORECASE) and not re.fullmatch(r"\s+", gap)
        if joiner and (max(b.ranks) <= min(a.ranks) or {"comma", "and"} & set(a.joins)):
            raise _several_ask(snippet)  # "1h 30m and 10m", "an hour and a half and 10 min", "2h & 45m & 30m"
        if re.fullmatch(r"\.?[^\S\n]+", gap) and (a.joins or b.joins or not plural):
            raise _several_ask(snippet)  # "2h 30m 1h 45m", "tt 2h 2h", "2 hrs. 2 hrs." (not "tts 3h 2h 1h", one per line)


def _known_word(w: str) -> bool:
    """A word that is never a (misspelled) unit: filler, a troop or count word, a keyword."""
    return bool(
        w in NEUTRAL or w in FILLER or re.fullmatch(rf"(?:{_COUNT_NOUNS}|st|nd|rd|th|x|k)", w)
        or any(s.rx.fullmatch(w) for s in _SPECS)
    )


def _number_ok(s: str, a: int, b: int, side: str, tok: Token | None = None, prev_tok: Token | None = None) -> bool:
    """s = the message with its times written as '§'. Is the number s[a:b] something of its own: a label ("A12", "v3",
    "#2"), a count ("3 waves", "12k", "2nd"), a list number ("1) 2h30 2) 1h45") or a village named 02? side is where
    the time it touches is: "after" it ("x3 3:06:08": a label) or "before" it ("3:06:08 x2": times two). tok: the
    time it comes after (side "before"): a count may follow a time that can't go on ("19:04:59, 3 waves", "2h 30m 15s
    3 catas"), not one that could take it as its next part ("2h30 3 catas", "2h 30 vills"). prev_tok: the time right
    before the number, if any (side "after": "3:06:08 2. 2:10:15" is numbering after a whole time)."""
    if not s[a].isdigit():
        return False  # "twenty minutes", "and a half": never a label
    head, tail = s[max(0, a - 40):a], s[b:b + 40]
    if re.match(rf"{_SP}*%", tail):
        return True  # "with 20% boots" (a speed change, "20% faster", asks elsewhere)
    if side == "before" and tok is not None and tok.looks_like_clock and re.search(
            rf"\N{{SECTION SIGN}}{_SP}*x{_SP}*$", head, re.IGNORECASE) and not re.match(r"[.,]\d", tail):
        return True  # "19:04:59 x 3": three waves landing then (a multiplied travel time asks in _check_meaning)
    rating = re.match(r"/(\d+)(?![\d:])", tail)
    if rating and rating.group(1) == s[a:b]:
        return True  # "10/10 would send again"
    frac = re.search(r"(?<![\w/.:])(\d+)/$", head)
    if frac and (int(frac.group(1)) < int(s[a:b]) <= 10 or frac.group(1) == s[a:b]):
        return True  # "wave 1/4 19:04:59": wave one of four
    if side == "before" and re.search(r"\N{SECTION SIGN}[.,]$", head):
        # glued to the time: "19:04:59.5", "19:04:59,5", "1:00.00" are a decimal or a third part (only "19:04:59.000",
        # a whole clock's exact second, is fine)
        return bool(tok is not None and not tok.unit and tok.has_seconds and re.fullmatch(r"0+", s[a:b]))
    prev = s[a - 1] if a else ""
    if s[a:b] == "3" and (prev == "<" or prev == ":" and head[-2:-1].isspace()) and not re.match(r"[\w:]", tail):
        return True  # "<3", ":3"
    complete = tok is None or (0 in tok.ranks if tok.unit else tok.has_seconds)
    right_after = tok is not None and re.search(rf"\N{{SECTION SIGN}}{_SP}*,?{_SP}*$", head)
    # "3:06:08 with 20 cats", "tt 3:06:08 - 3 nukes": a joiner word after a whole time, then a count
    joined = tok is not None and re.search(rf"\N{{SECTION SIGN}}{_SP}*(?:with|and|plus|n|&|-|\+){_SP}+$", head, re.IGNORECASE)
    count = re.match(rf"(?:{_SP}*(?:or|to|-|/){_SP}*\d+)?{_SP}+(?:{_COUNT_NOUNS}){_NOT_LETTER}", tail) or re.match(
        rf"/\d+{_SP}+of{_SP}+(?:(?:my|our|the|his|their){_SP}+)?[^\W\d_]{{2,}}", tail)
    # "tt 3:06:08 and 1 more": one more second? (not "and 2 more nukes", "and 3 more after")
    more_only = re.match(
        rf"{_SP}+more\b(?!{_SP}+(?:{_COUNT_NOUNS}|{_TROOP_WORDS}|after|follow\w*|coming|to{_SP}+come){_NOT_LETTER})", tail)
    # "travel 2h 30m, 4 waves" (not "travel 2h30, 2 vills": two villages, one time?)
    comma = tok is not None and re.search(rf"\N{{SECTION SIGN}}{_SP}*,{_SP}*$", head) and not re.match(
        rf"{_SP}+(?:vills?|villages?|accounts?|players?){_NOT_LETTER}", tail)
    if count and (complete or not right_after or comma) and not (more_only and (not complete or joined or right_after and not comma)):
        # "19:04:59, 3 waves", "2h30m with 3 waves", "19:04:59, 4 more follow" (not "2h30 3 catas": 2:30:03?
        # "3 hrs 6 mins and 8 more", "19:04:59 + 1 more")
        return True
    if s[b:b + 1] == "|" and re.match(r"\|\s*-?\d", tail):
        return True  # a coordinate (12|-34)
    if complete and tok is not None and (right_after or joined) and re.match(rf"{_SP}+[^\W\d_]{{2,}}", tail):
        word = re.match(r"[^\W\d_]+", tail.lstrip()).group(0).lower()
        signed = joined and re.search(rf"(?:[-+]|plus){_SP}+$", head, re.IGNORECASE)
        if not re.fullmatch(rf"(?:{_UNIT}|{_UNIT_WORDS}|{_HOURISH}|{_OFF_WORDS}|and|n|plus|minus|with|x|times|less|ish|or)",
                            word, re.IGNORECASE) and word not in _LABEL_STOP and not any(
                                sp.rx.fullmatch(word) for sp in _SPECS) and (
                                    not signed or re.fullmatch(_TROOP_WORDS, word)):
            # "19:04:59, 15 fields": a count after a time that can't go on (not "19:04:59 2 travel"); after a sign only
            # troops ("- 300 praetorians", not "- 1 earlier", "+ 1 secound")
            return True
    if prev == "#" or prev == "_" and a >= 2 and s[a - 2].isalnum():
        return True  # "#2", "DT_1" (an "_" left in the text is inside a name: _normalize spaced out the others)
    label = re.search(r"(?<![\w'])([^\W\d_][\w'-]+)" + _SP + r"+$", head)
    if side == "after" and label and b - a <= 2 and (
        label.group(1) in ("vill", "village", "villa") or not (
            label.group(1) in _LABEL_STOP or any(sp.rx.fullmatch(label.group(1)) for sp in _SPECS if not sp.noun)
        )
    ):
        return True  # "Off 1 3:06:08", "Def 2 2:10:15": a village named with a number (not "land 1 9:04:59")
    if prev.isalpha():
        glued = re.search(r"[^\W\d_]+$", head).group(0).lower()
        if glued in ("and", "n", "plus", "with", "och", "og", "und", "et", "minus"):
            return False  # "1h and5": a joiner, not a label
        if head[-len(glued) - 1:-len(glued)] == "\N{SECTION SIGN}":
            return False  # "3:06m08s": letters glued to the time itself, not a label
        if glued == "x" and side == "before":
            # "19:04:59 x3" (3 waves landing then), "3:06:08 x3 server" (not "3:06:08 x2": times two)
            return bool(tok is not None and tok.looks_like_clock or re.match(r"\s*(?:server|srv|serv\w*|speed)\b", tail))
        return True
    if s[b:b + 1].isalpha():
        return re.match(r"[^\W\d_]+", s[b:]).group(0) in ("st", "nd", "rd", "th", "k", "x")
    line_end = s.find("\n", b)
    line_end = len(s) if line_end < 0 else line_end
    numbered = re.match(rf"[.)]{_SP}+", tail)
    if numbered and b - a <= 2 and "\N{SECTION SIGN}" in s[b + numbered.end():line_end]:
        before = s[s.rfind("\n", 0, a) + 1:a]
        if s[b] == ")" and before.count("(") <= before.count(")"):
            return True  # "1) 2h30 2) 1h45" (not "(tt 2h 30)")
        if s[b] == "." and re.fullmatch(r"\s*|.*(?://|\||,|;)\s*", before):
            return True  # "01. 0:30:00 // 02. 0:45:00" (not "3:06 08. land ...")
        last = tok if side == "before" else prev_tok
        if s[b] == "." and last is not None and last.has_seconds and re.search(rf"\N{{SECTION SIGN}}{_SP}+$", before):
            return True  # "1. 3:06:08 2. 2:10:15": numbering after a whole time
        line = s[s.rfind("\n", 0, a) + 1:line_end]
        nums = [int(x) for x in re.findall(rf"(?<![\w.:,])(\d{{1,2}})\.{_SP}+\N{{SECTION SIGN}}{{7}}", line)]
        if s[b] == "." and len(nums) >= 2 and nums == list(range(1, len(nums) + 1)):
            return True  # "tts 1. 3:06:08 2. 2:10:15", "land 19:04:59: 1. 3:06:08 2. 2:10:15": they count up from 1
    if re.fullmatch(r"0\d{1,2}", s[a:b]) and (
        re.match(rf":?{_SP}+\N{{SECTION SIGN}}", tail)
        or (side == "before" and re.search(rf"\N{{SECTION SIGN}}{_SP}+-{_SP}*$", head)
            and re.match(rf"{_SP}*(?:$|\n|,)", tail))
    ):
        return True  # "my 02 2:10:15", "01: 3:06:08", "3:06:08 - 01": the village 02 (zero-padded: not a part of a time)
    return False


def _stray_number(s: str, tokens: list[Token]) -> tuple[int, int, Token] | None:
    """The first number that touches a time (only whitespace and one joiner between) without being part of it."""
    starts = [t.start for t in tokens]
    for m in _NET_NUM_RE.finditer(s):
        a, b = m.span()
        if "\N{SECTION SIGN}" in s[a:b]:
            continue
        i = bisect.bisect_left(starts, b)  # tokens[i:] start at or after the number, tokens[:i] end before it
        left = tokens[i - 1] if i and tokens[i - 1].end <= a else None
        if left and _NET_JOIN_RE.fullmatch(s, left.end, a) and not _number_ok(s, a, b, "before", left):
            return a, b, left
        right = tokens[i] if i < len(tokens) else None
        if right and _NET_JOIN_RE.fullmatch(s, b, right.start) and not _number_ok(
                s, a, b, "after", prev_tok=left if left and _NET_JOIN_RE.fullmatch(s, left.end, a) else None):
            return a, b, right
    return None


_UNIT_SPELLINGS = ("min", "mins", "minute", "minutes", "hour", "hours", "hr", "hrs", "sec", "secs", "second", "seconds")


def _edits(a: str, b: str) -> int:
    """Edits (insert, delete, change, swap two letters) from a to b."""
    d = {(i, -1): i + 1 for i in range(-1, len(a))} | {(-1, j): j + 1 for j in range(-1, len(b))}
    for i, x in enumerate(a):
        for j, y in enumerate(b):
            d[i, j] = min(d[i - 1, j] + 1, d[i, j - 1] + 1, d[i - 1, j - 1] + (x != y))
            if i and j and x == b[j - 1] and a[i - 1] == y:
                d[i, j] = min(d[i, j], d[i - 2, j - 2] + 1)
    return d[len(a) - 1, len(b) - 1]


@functools.lru_cache(maxsize=4096)
def _typo_unit(word: str) -> bool:
    """A misspelled unit ("minuts", "mintues", "secodns", "houre", "mnts"), not a word Billy knows ("hits", "mine")."""
    w = word.lower()
    if len(w) < 3 or len(w) > 9 or w[0] not in "mhs" or _known_word(w):
        return False
    return any(abs(len(w) - len(u)) <= 2 and _edits(w, u) <= (1 if len(u) <= 4 else 2) for u in _UNIT_SPELLINGS) or bool(
        re.fullmatch(r"m[iy]?n\w*|hou?r\w*|h[iy]?u?rs?|se[ck]\w*|mnts?", w))


def _typo_unit_after(row: str) -> re.Match | None:
    """A number with a misspelled unit in a list row that has no time ("C03 90 minuts")."""
    for m in re.finditer(rf"(?<![\w.:])\d+(?:[.,]\d+)?{_SP}*([^\W\d_]+)", row):
        if _typo_unit(m.group(1)):
            return m
    return None


def _seconds_of(t: Token) -> int:
    parts = [int(x) for x in t.text.split(":")]
    return parts[0] * 3600 + parts[1] * 60 + parts[2] if len(parts) == 3 else parts[0] * 60 + parts[1]


def _check_meaning(text: str, kind_low: str, net: str, tokens: list[Token]) -> None:
    """What the times are written next to: another day, another time zone, a correction, a sum. Billy asks."""
    clocks = [t for t in tokens if t.looks_like_clock]
    day = _DAY_WORD_RE.search(kind_low) or _DATE_RE.search(net) or _ORDINAL_DATE_RE.search(net) or re.search(
        r"\b(?:on|op|ops|this|next|for|till|until|by|coming)\s+(?:mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)\b", kind_low
    ) or next((m for t in clocks for m in [  # "land sat 19:04:59" (not a list label: "Mon 3:06:08")
        re.search(r"\b(?:mon|tue|wed|thu|thur|fri|sat|sun)\.?[^\S\n]*$", kind_low[max(0, t.start - 12):t.start]),
        re.match(r"[^\S\n]*(?:mon|tue|wed|thu|thur|fri|sat|sun)\b", kind_low[t.end:t.end + 12])] if m), None)
    for m in [] if day else _SHORT_DATE_RE.finditer(net):
        x, y = re.split(r"[/.]", m.group(0))[:2]
        if "/" in m.group(0) and (int(x) < int(y) <= 10 or x == y):
            continue  # "wave 1/4", "10/10": a fraction or a score, not a date
        # "05/12" or "05.12" anywhere ("op 05/12: land ..."), "12/05", "05/12 19:04:59", "on 5.12", "land 5.12 at 19:04:59"
        # (not "1.12 land 19:04:59": a dotted number that isn't zero-padded is a date only next to the clock)
        if m.group(1) or "/" in m.group(0) or re.search(r"\b(?:on|land\w*|hits?|arriv\w*)\s+$", net[max(0, m.start() - 20):m.start()]) or m.group(1) and re.fullmatch(
                r"[\s(\[]*(?:billy\W*)?", net[:m.start()]) or any(
            (t.start >= m.end() and re.fullmatch(r"[\s)\]]*(?:at\s+)?", net[m.end():t.start]))
            or (t.end <= m.start() and re.fullmatch(r"[\s(\[,]*", net[t.end:m.start()])) for t in clocks
        ):
            day = m
            break
    if day:
        raise NotUnderstood(
            f"I plan every time within the next 23 hours, so I can't place `{day.group(0).strip()}`. Ask me again "
            f"on the day (closer to it), and give me just the times."
        )
    zone = _ZONE_RE.search(kind_low) or next(
        (m for t in tokens if t.can_be_clock and not t.unit
         and not re.search(rf"\b(?:{DURATION_WORDS})\W*$", kind_low[max(0, t.start - 20):t.start])
         for m in [_ZONE_AFTER_TIME_RE.match(kind_low[t.end:t.end + 40])]
         if m and not re.match(r"[^\S\n]*\)?[^\S\n]*:?[^\S\n]*\d{1,3}:\d\d", kind_low[t.end + m.end():])), None)
    # (not "land 19:04:59 West 3:06:08 East 2:10:15": a word right before the next time is its label)
    if zone:
        raise NotUnderstood(
            f"All my times are server time (London, https://time.is/London), so I can't use "
            f"`{zone.group(0).strip(' (')}`. Give me the times in server time."
        )
    for i, t in enumerate(tokens):
        earlier = any(o.looks_like_clock == t.looks_like_clock for o in tokens[:i])
        later = any(o.looks_like_clock == t.looks_like_clock for o in tokens[i + 1:])
        if not earlier and not later:
            continue  # a correction needs another time of the same kind: then there is something to correct
        corr = _CORRECTION_BEFORE_RE.search(kind_low, max(0, t.start - 60), t.start)
        if corr and not earlier and not re.match(r"not|instead|rather", corr.group(0)):
            corr = None  # only "not 3:06:08 but 3:06:09", "instead of 3:06:08, 3:06:09" correct a LATER time
        between = _BETWEEN_CORRECTION_RE.fullmatch(kind_low, tokens[i - 1].end, t.start) if earlier else None
        if between and re.search(r"[-=]>|\N{RIGHTWARDS ARROW}|=|\(", between.group(0)) and (
            tokens[i - 1].looks_like_clock != t.looks_like_clock or _COUNTDOWN_AFTER_RE.match(kind_low[t.end:])
        ):
            between = None  # "hit 19:04:59 -> 3:06:08", "B07 2:10:15 -> 19:04:59": an arrow to the other kind of time;
            # "1h 5m (2h 10m left)": a countdown in brackets (the countdown ask says it better)
        if corr or between:
            raise NotUnderstood(
                f"I see a correction next to `{t.text}`, and I can't tell which time counts. Edit your message so it "
                f"only has the right times, and I'll update my answer."
            )
    star = next((m for m in re.finditer(r"\*", net) if not re.search(r"(?:^|\n)[^\S\n]*$", net[:m.start()])
                 or not re.match(r"\*[^\S\n]", net[m.start():])), None)  # not a "* 3:06:08 A12" bullet
    if star and not re.match(rf"\*{_SP}*\d+{_SP}+(?:{_COUNT_NOUNS}){_NOT_LETTER}", net[star.start():]):  # "*2 waves"
        after = [t for t in tokens if t.end <= star.start()]
        if after and re.fullmatch(r"\s*", net[after[-1].end:star.start()]) and re.match(r"\*\s*\d", net[star.start():]):
            raise NotUnderstood(_ARITH_ASK)
        if re.match(r"\*\s*[\d\N{SECTION SIGN}]", net[star.start():]):
            raise NotUnderstood(
                "I see a `*` correction, and I can't tell which time counts. Edit your message so it only has the "
                "right times, and I'll update my answer."
            )
    for a, b in zip(tokens, tokens[1:]):
        if _SUM_GAP_RE.fullmatch(kind_low, a.end, b.start):
            if a.looks_like_clock == b.looks_like_clock or len(tokens) > 2:
                raise NotUnderstood(_ARITH_ASK)  # "3:06:08 + 0:00:01", "19:04:59 + 0:00:01 travel 3:06:08"
        minus = _MINUS_GAP_RE.fullmatch(kind_low, a.end, b.start)
        if minus and not a.looks_like_clock and not b.looks_like_clock and (
            re.search(r"minus|less", minus.group(0)) or _seconds_of(b) < 60
        ):
            raise NotUnderstood(_ARITH_ASK)  # "3:06:08 minus 0:00:01", "19:04:59 - 3:06:08 - 0:00:01"
    def multiplied(t: Token) -> bool:
        m = _MULTIPLY_RE.match(net[t.end:t.end + 60])
        # "19:04:59 x3", "19:04:59 x 3 nukes": three waves landing then (not "tt 03:06:08 x2", "01:33:04 times 2", "x1.5")
        return bool(m) and not (
            t.looks_like_clock and re.fullmatch(rf"{_SP}*x{_SP}*\d+", m.group(0), re.IGNORECASE)
            and not re.search(rf"\b(?:{DURATION_WORDS}|my|own)\W*$", kind_low[max(0, t.start - 20):t.start])
        )

    if any(multiplied(t) for t in tokens) or _DIVIDE_RE.search(net) or _PERCENT_RE.search(net):
        raise NotUnderstood(_ARITH_ASK)  # "3:06:08 x2", "9:18:24 /3", "tt 03:06:08 x2"
    speeds = {m.group(1).replace(",", ".") for m in _SPEED_RE.finditer(net)
              if not re.match(rf"{_SP}*\N{{SECTION SIGN}}", net[m.end():m.end() + 10])}
    if len(speeds) > 1 or re.search(
        r"\b(?:on|at|for|in)\s+(?:1\s*x|x\s*1)\b|\b(?:1\s*x|x\s*1)\s+speed\b|\b\d+(?:[.,]\d+)?\s*x\s+(?:faster|slower|quicker"
        r"|speed\w*\s+(?:boost|bonus|arti\w*|artefact\w*|artifact\w*|tournament|ts|boots|items?))\b"  # not "3x speed server"
        r"|\b(?:without|w/o|no|minus|excluding|excl\.?|not\s+counting|before)\s+(?:the\s+|my\s+|a\s+)?"
        r"(?:ts|tournament\s+square|boots|arti(?:fact|efact)?s?)\b", kind_low
    ):
        raise NotUnderstood(
            "Give me the travel time your own rally point shows (H:MM:SS): it already counts the server speed, "
            "your tournament square and your hero's items, so I don't convert between speeds."
        )


def _scan(text: str) -> _Scan:
    text = _normalize(text)
    # "Kalle:3:06:08", "tt:3:06:08", "cap:2h30m", "2h:30m" (a word that ends in a letter), "A12:2:10:15" (a label
    # before a whole H:MM:SS) and "A1:2h30m", "v2:45m" (a label before a unit time) -> a space instead of the colon (same
    # length). Not "tt3:06:08", "tt2:30h": after a keyword those digits are the hours.
    amb = _GLUED_LABEL_H_RE.search(text)
    if amb:  # "v2:30h": the village v2 and 30 hours, or 2:30 hours?
        raise _glued_label_ask(amb.group(0))
    text = _GLUED_COLON_RE.sub(lambda m: next(g for g in m.groups() if g) + " ", text)
    raw_low = text.lower()
    low = raw_low
    mention_spans = [(m.start(), m.end()) for m in MENTION_RE.finditer(low)]
    for a, z in mention_spans:
        low = _blank(low, a, z)
    name_spans = [(m.start(), m.end()) for m in FROM_NAME_RE.finditer(text)]
    for a, z in name_spans:
        low = _blank(low, a, z)  # "from Hit Squad", "at A12": a place, not a keyword
    kind_low = low  # before question masks: "start the palace at what time ..." is still a build
    low, _ = _mask_questions(low, SEND_QUESTION_RES)
    low, asks_landing = _mask_questions(low, LAND_QUESTION_RES)
    if not asks_landing and _SEND_WITH_SUBJECT_RE.search(low):
        # "if i send 15:58:51 tt 3:06:08 when it lands": with "i send" first, a question even without '?' or "does"
        low, asks_landing = _mask_questions(low, [_LAND_QUESTION_AT_END_RE])

    if DOTTED_TIME_RE.search(text):
        x = DOTTED_TIME_RE.search(text).group(0)
        raise NotUnderstood(f"I read times with colons: write `{x.replace('.', ':')}`, not `{x}`.")
    tokens: list[Token] = []
    for m in TIME_RE.finditer(text):
        h, s = m.group(1), m.group(3)
        t = Token(m.group(0), m.start(), m.end(), int(h), s is not None)
        unit = re.match(rf"{_SP}*(?:{_H_UNIT}){_NOT_LETTER}", text[t.end:], re.IGNORECASE)
        if unit and s is None:
            # "2:30h": hours and minutes, not minutes and seconds ("2:30h 15s" goes on with the seconds)
            parts = [_Part(t.start, t.end + unit.end(), frozenset({2, 1}), int(h) * 3600 + int(m.group(2)) * 60)]
            joins: list[str] = []
            if int(m.group(2)) < 60:
                while _extend(text, parts, joins):
                    pass
            u = _unit_token(text, parts, joins)
            if int(m.group(2)) >= 60:
                u.text = f"{int(h)}:{m.group(2)}:00"  # not a time: the timing maths asks about it
            t = u
        tokens.append(t)
    skipped_in: list[tuple[int, int, bool]] = []  # "in 45m": (start, end, a remark like "back in 10 min")
    covered = bytearray(len(text) + 1)  # inside a clock token already
    for t in tokens:
        covered[t.start:t.end] = b"\x01" * (t.end - t.start)
    pos = 0
    for m in re.finditer(
        rf"(?:(?<![\w.,:'])|(?<=\s')|(?<=^'))(?=\d|(?:{_NUM_WORD}|half|quarter)\b)"
        r"|(?:(?<=\btt)|(?<=\bbt)|(?<=\btravel)|(?<=\btrvl)|(?<=\btakes)|(?<=\btook))(?=\d)",  # "tt2h30m", "travel2h30"
        text, re.IGNORECASE,
    ):
        start = m.start()
        if start < pos or covered[start]:
            continue
        first = _part_at(text, start)
        if first is None:
            continue
        parts, joins = [first], []
        while _extend(text, parts, joins):
            pass
        pos = parts[-1].end
        before = raw_low[max(0, start - 200):start]
        if re.search(r"\bin(?:\s+(?:like|about|approx\w*|around|roughly|ca\.?|just|only))?\s*$", before) and not re.search(
            rf"\b(?:{_LANDV}|takes?|took|travel\w*|tt)\s+in(?:\s+(?:like|about|approx\w*|around|roughly|ca\.?|just|only))?\s*$",
            before
        ):
            # "back in 10 min", "hits in 20 min": a remark or a countdown, not a travel time
            skipped_in.append((start, pos, bool(_REMARK_IN_RE.search(before[_clause_start(before, len(before)):]))))
            continue
        tokens.append(_unit_token(text, parts, joins))
    tokens.sort(key=lambda t: t.start)
    if not tokens:
        raise NotUnderstood("I didn't find any times in that. Write times as HH:MM:SS, e.g. 19:04:59.")
    for m in re.finditer(r"\d+(?::\d+)+", text):
        if not any(t.start <= m.start() and m.end() <= t.end for t in tokens):
            raise NotUnderstood(f"I can't read `{m.group(0)}` as a time. Write times as HH:MM:SS, e.g. 19:04:59.")
    day = _DAY_PART_RE.search(text)
    if day:
        raise NotUnderstood(
            f"I plan every time within the next 23 hours, so I can't use `{day.group(0).strip()}`. Give me travel and "
            f"build times as H:MM:SS, and ask me again closer to the day for anything later."
        )
    frac = _FRACTION_RE.search(text)
    if frac:
        raise _exact_ask(frac.group(0))
    starts = [t.start for t in tokens]
    for t in tokens:
        if AMPM_RE.match(text[t.end:]):
            raise NotUnderstood("Server time is a 24-hour clock: write `19:04:59`, not `7:04:59 pm`.")
        if _OFFSET_AFTER_TIME_RE.match(text[t.end:]):
            raise NotUnderstood(_OFFSET_ASK)
        k = bisect.bisect_right(starts, t.start)
        if k < len(tokens) and _OR_GAP_RE.fullmatch(text, t.end, tokens[k].start) and (
                t.unit or ":" in t.text) and (tokens[k].unit or ":" in tokens[k].text) and (
                tokens[k].looks_like_clock == t.looks_like_clock):
            # "tt 2:14:33 or 2:15:00": two times, one of them right (not "2:14:33 or so": the vague ask below)
            raise NotUnderstood(
                f"I see `{text[t.start:tokens[k].end]}`, and I can't tell which time counts. Edit your message so it "
                f"only has the right time, and I'll update my answer."
            )
        vague = _VAGUE_AFTER_TIME_RE.match(text[t.end:])
        if vague:
            raise NotUnderstood(
                f"Is `{' '.join(text[t.start:t.end + vague.end()].split())}` exact? Give me the exact time from the "
                f"rally point as H:MM:SS, e.g. `{t.text if t.has_seconds else '1:30:00'}`."
            )
        hour_marker = _HOURISH_AFTER_RE.match(text[t.end:]) if not t.has_seconds else None
        if hour_marker and not _hour_word(re.search(r"[^\W\d_]+", hour_marker.group(0)).group(0)):
            hour_marker = None  # "my travel 7:29 hf", "3:06 hurry": chat, not a misspelled hours marker
        if hour_marker:
            hh, mm = t.text.split(":")
            raise NotUnderstood(
                f"Is `{' '.join(text[t.start:t.end + _HOURISH_AFTER_RE.match(text[t.end:]).end()].split())}` hours and "
                f"minutes, or minutes and seconds? Write it as H:MM:SS (`{int(hh)}:{mm}:00` or `0:{int(hh):02d}:{mm}`)."
            )
        hourish = _HOURISH_BEFORE_RE.search(text, max(0, t.start - 40), t.start)
        if hourish:
            raise _exact_ask(text[hourish.start():t.end])
        if t.unit:
            w = _WORD_BEFORE_UNIT_RE.search(text, max(0, t.start - 40), t.start)
            k = bisect.bisect_right(starts, w.start()) - 1 if w else -1
            if w and not (k >= 0 and tokens[k].start <= w.start() < tokens[k].end) and not (
                _known_word(w.group(1).lower()) if text[w.start(1) - 1].isspace()
                else re.fullmatch(rf"(?:{_COUNT_NOUNS}|st|nd|rd|th|x|k)", w.group(1).lower())
            ):
                raise _exact_ask(text[w.start():t.end])  # "2 hiurs 30 min", "2u 30m", "1hand 5m", "3u 6m"
            before = text[max(0, t.start - 30):t.start]
            vague_before = _VAGUE_BEFORE_UNIT_RE.search(before.lower())
            if vague_before or re.match(r"\+(?![\s(\[]*[\d(\[])", text[t.end:t.end + 10]):
                # "1h+", "3:06 hours+", "less than an hour", "under 2h", "2 or 3 hours"
                shown = (before[vague_before.start():] if vague_before else "") + text[t.start:t.end]
                raise NotUnderstood(
                    f"Is `{' '.join(shown.split())}` exact? Give me the exact time from the rally point as "
                    f"H:MM:SS, e.g. `{t.text}`."
                )
        glued = re.compile(r"[^\W\d_]{1,4}\d\w*").match(text, t.end)
        if glued:
            raise _exact_ask(text[t.start:glued.end()])  # "3:06m08s", "19:04:59x2"
        word = re.search(r"[^\W\d_]+$", text[max(0, t.start - 30):t.start]) if not t.unit and not t.has_seconds else None
        if word and not re.fullmatch(_DUR_KEY, word.group(0), re.IGNORECASE) and not (
                re.fullmatch(_UNIT, word.group(0), re.IGNORECASE) and text[word.start() + max(0, t.start - 30) - 1:][:1].isdigit()):
            # "v2:45", "A12:45": the label v2 / A12 and 45 (what?), or v / A with 2:45 / 12:45? ("tt9:05" is fine;
            # "3h06:08" is a unit glued to a number: the asks below say it better)
            raise _glued_label_ask(text[t.start - len(word.group(0)):t.end])
        if not (t.unit and 0 in t.ranks) and not (not t.unit and t.has_seconds):
            nw = re.match(rf"{_SP}*(?:,|&|and|n|\+)?{_SP}*(?:{_NUMBER_WORDS})(?:[\s-]+(?:{_NUMBER_WORDS}))?\b"
                          rf"(?!{_SP}+(?:{_COUNT_NOUNS}|of){_NOT_LETTER})", text[t.end:], re.IGNORECASE)
            if nw:  # "an hour thirty", "two hours fifteen", "2h forty five": the minutes in words
                raise _exact_ask(text[t.start:t.end + nw.end()])
    for m in COORD_RE.finditer(low):
        if any(t.start < m.end() and m.start() < t.end for t in tokens):
            continue  # "3:06:08 | 2 waves" is not a coordinate
        name_spans.append((m.start(), m.end()))  # kept for labels ("12|-34"), blanked for the offset check
        low = _blank(low, m.start(), m.end())
    if re.search(r"\b(?:troops\s+needs\s+to\s+be\s+sent|troops\s+land|start\s+building|building\s+finishes)\s+at\s+exactly\s*:",
                 low):
        raise NotUnderstood(  # a quoted answer of mine: "> Troops needs to be sent at exactly: 15:58:51 / and with tt 2:10:15?"
            "That looks like one of my answers. Give me the landing time and your travel time again, e.g. "
            "`billy land HH:MM:SS travel H:MM:SS`."
        )
    if _PERCENT_RE.search(low):
        raise NotUnderstood(_ARITH_ASK)  # "+20% speed from boots" (before the "+20" offset check)
    off = OFFSET_RE.search(low)
    if off:
        raise _offset_ask(low, off.start())
    for t in tokens:
        if t.looks_like_clock and t.hours > 0:
            continue  # a clock: "land 19:04:59 before the chiefs follow" (the landing clause has its own check)
        sent_before = re.search(r"\b(?:send\w*|sent|leav\w*|left|go|goes|launch\w*)[^\S\n]+(?:[\w']+[^\S\n]+)?$",
                                low[max(0, t.start - 30):t.start])
        # "he gets home 9:05 later": his return, not an offset
        home_before = re.search(r"\b(?:home|back|returns?|returning|returned)[^\S\n]+(?:in[^\S\n]+)?$",
                                low[max(0, t.start - 30):t.start])
        if (_CLOCK_OFFSET_AFTER_RE.match(low, t.end) and not sent_before and not home_before) or (
                _CLOCK_OFFSET_BEFORE_RE.search(low[max(0, t.start - 30):t.start])
                and not re.search(r"\b(?:lvls?|levels?)\s+each\s*$", low[max(0, t.start - 30):t.start])):
            # "remind me 0:05:00 before", "2nd wave 1:00:00 later", "every 1:00:00" (not "2 lvls each 1:05:03": the level ask)
            raise _offset_ask(low, t.start)

    # the safety net: the message with its times written as '§' (mentions, coordinates and remarks blanked)
    net = raw_low
    for a, z in mention_spans + [(a, z) for a, z, _ in skipped_in]:
        net = _blank(net, a, z)
    for m in COORD_RE.finditer(net):
        if not any(t.start < m.end() and m.start() < t.end for t in tokens):
            net = _blank(net, m.start(), m.end())
    for t in tokens:
        net = net[:t.start] + "\N{SECTION SIGN}" * (t.end - t.start) + net[t.end:]
    _check_meaning(text, kind_low, net, tokens)
    _check_unit_neighbours(text, kind_low, tokens)
    stray = _stray_number(net, tokens)
    if stray:
        a, b, t = stray
        raise _exact_ask(text[min(a, t.start):max(b, t.end)])
    broken = _BROKEN_TIME_RE.search(net)
    if broken:
        raise NotUnderstood(f"I can't read `{broken.group(0)}` as a time. Write times as H:MM:SS, e.g. `2:10:15`.")
    rows = list(re.finditer(r"[^,;|\n]+", net))
    if sum("\N{SECTION SIGN}" in r.group(0) for r in rows) >= 2:
        for r in rows:  # a list row whose time has no separators ("A 3:06:08, B 21015, C 1:05:33"): never dropped
            bad = None if "\N{SECTION SIGN}" in r.group(0) else re.search(
                rf"(?<![\w.:])\d{{4,6}}(?![\w.:])(?!{_SP}*(?!(?:ok|okay|pls|plz|please|thx|thanks|ty|asap|now|sharp)\b)"
                rf"[^\W\d_])", r.group(0)) or _typo_unit_after(r.group(0))
            if bad:
                raise NotUnderstood(
                    f"I can't read `{text[r.start():r.end()].strip()}`: is there a time in it? Write times as H:MM:SS, "
                    f"e.g. `2:10:15`."
                )
    lines = net.split("\n")
    if sum("\N{SECTION SIGN}" in ln for ln in lines) >= 2:
        offset = 0
        for ln in lines:
            if "\N{SECTION SIGN}" not in ln:
                for m in re.finditer(r"(?<!\d)\d+(?:[.,]\d+)?(?!\d)", ln):
                    word = re.match(rf"{_SP}+([^\W\d_]{{2,}})", ln[m.end():])
                    if word and not re.fullmatch(rf"(?:{_UNIT}|{_UNIT_WORDS}|{_HOURISH})", word.group(1), re.IGNORECASE) and not (
                            _typo_unit(word.group(1))):
                        continue  # "(20 cats)", "gl 2 all", "sending 500 def": a count in a chat line, not a time
                    if not _number_ok(net, offset + m.start(), offset + m.end(), "after"):
                        raise NotUnderstood(
                            f"I can't read `{text[offset:offset + len(ln)].strip()}`: is there a time in it? Write "
                            f"times as H:MM:SS, e.g. `2:10:15`."
                        )
            offset += len(ln) + 1
    return _Scan(text, raw_low, low, kind_low, asks_landing, mention_spans, name_spans, tokens, skipped_in)


PINNED_ROLES = ("target", "send", "duration", "return")


def understand(text: str, *, pinned: tuple[str, Sequence[str]] | None = None) -> Request:
    """The message as a Request, or NotUnderstood (Billy asks).

    pinned: (kind, a role per time token) decided elsewhere (two AI readings that agree, see router._rescue),
    in this module's words: "target", "send", "duration", "return". Then the rules don't work out which time is
    which, but everything else still runs exactly as for any message: the checks for what a reading of the roles
    can't fix (a countdown, HIS travel or send time, "a second after", a home-arrival clock, a stray unit
    duration) still ask, and the list labels and the tense of a send time are the rules' own.
    """
    scan = _scan(text)  # the same tokenizer as time_tokens()
    req = _understand(scan, pinned)
    tomorrow, yesterday = _TOMORROW_RE.search(scan.kind_low), _YESTERDAY_RE.search(scan.kind_low)
    if tomorrow and yesterday:
        raise NotUnderstood("You wrote both yesterday and tomorrow, so I can't tell which day you mean. Give me just the times.")
    if tomorrow or yesterday:
        req.day = "tomorrow" if tomorrow else "yesterday"
    return req


def _understand(scan: _Scan, pinned: tuple[str, Sequence[str]] | None) -> Request:
    text, low, kind_low, asks_landing = scan.text, scan.low, scan.kind_low, scan.asks_landing
    mention_spans, name_spans, tokens = scan.mention_spans, scan.name_spans, scan.tokens
    if pinned is not None:
        pinned_kind, pinned_roles = pinned[0], list(pinned[1])
        if (pinned_kind not in ("send", "build", "follow") or len(pinned_roles) != len(tokens)
                or any(r not in PINNED_ROLES for r in pinned_roles)):
            raise ValueError(f"not a reading of this message's {len(tokens)} time(s): {pinned!r}")

    q = re.match(
        rf"\s*(?:when|what\s+time)\s+(?:it|we|i|they|he|my\s+\w+|the\s+\w+)\s+(?:will\s+)?(?:{_LANDV})\s+(?:at\s+)?(\d{{1,2}}:\d\d:\d\d)",
        low,
    )
    if q and pinned is None:
        raise _direction_ask(q.group(1), False)
    follow_words = bool(FOLLOW_WORD_RE.search(low)) or any(
        not _FOLLOW_SUBJECT_RE.search(low[: m.start()])
        and not re.search(r"[a-z]", re.sub(r"\b(?:pls|please|and|then|billy)\b", "", low[_clause_start(low, m.start()):m.start()]))
        for m in _BARE_FOLLOW_RE.finditer(low)
    ) or bool(
        re.search(r"\b(?:he|his|they|their|him|enemy)\b", low)
        and re.search(r"\d\s+(?:home|back)\b|\b(?:home|back)\s+\d", low)
        and _MY_RE.search(low)
    )
    for m in FOLLOW_PHRASE_RE.finditer(low):
        low = _blank(low, m.start(), m.end())  # "follow home" says the mode; its "home" labels no time
    cues = [
        c for c in _cues(low, follow_words)
        if not (c.role == "return" and " " in text[c.start:c.end].strip()
                and all(w[:1].isupper() for w in text[c.start:c.end].split()))
    ]
    keyword_ends = frozenset(c.end for c in cues)
    n = len(tokens)

    # Regions: the text before a time (after the clause break) and after it (before the break).
    pre_region: list[tuple[int, int]] = []
    own_clause: list[tuple[int, int]] = []
    post_region: list[tuple[int, int]] = [(0, 0)] * n
    shared = [False] * n
    for i, t in enumerate(tokens):
        gs = tokens[i - 1].end if i else 0
        found = _breaks(low, gs, t.start, keyword_ends)
        b = found[0] if found else None
        own_clause.append((found[-1].end() if found else gs, t.start))  # the time's own clause
        if not i:
            pre_region.append((0, t.start))  # keywords anywhere before the first time
        elif b:
            post_region[i - 1] = (gs, b.start())
            pre_region.append((found[-1].end(), t.start))
        else:
            pre_region.append((gs, t.start))
            if i:
                post_region[i - 1] = (gs, t.start)
                shared[i] = True
    last = tokens[-1]
    found = _breaks(low, last.end, len(low), keyword_ends)
    post_region[-1] = (last.end, found[0].start() if found else len(low))

    def within(a: int, z: int) -> list[_Cue]:
        return [c for c in cues if c.start >= a and c.end <= z]

    pre_cues: list[_Cue | None] = []
    for i, t in enumerate(tokens):
        pre_cues.append(_pick_prefix(within(*pre_region[i]), low, t))
    for i, t in enumerate(tokens):
        a, z = post_region[i]
        if i + 1 < n and shared[i + 1] and pre_cues[i + 1] is not None:
            z = min(z, pre_cues[i + 1].start)  # that keyword already belongs to the next time
        post = _pick_postfix(within(a, z), low, t, z)
        _combine(t, pre_cues[i], post, low)
        if t.role == "target" and t.cue is pre_cues[i] and t.cue.spec.weak:
            if post is not None and post.role == "target":
                pass  # "for the 19:04:59 hit": the noun after the time confirms it
            elif low[t.cue.start:t.cue.end] in ("at", "@"):
                _resolve_at(t, low)
            else:
                clause = low[_clause_start(low, t.cue.start):t.cue.start]
                if not re.search(rf"\b(?:{TARGET_WORDS}|{_SEND_WORDS})\b", clause):
                    t.low_conf = True  # only 'for' says this is the landing ("send def for 19:04:59" is sure)

    # "15:58:51 + 3:06:08": a clock plus a travel time is a send time.
    for i in range(n - 1 if pinned is None else 0):
        plain = _SUM_GAP_RE.fullmatch(low, tokens[i].end, tokens[i + 1].start)
        pluses = list(_PLUS_IN_GAP_RE.finditer(low, tokens[i].end, tokens[i + 1].start))
        # a '+' right between the two times; not "19:04:59 (nuke + chiefs), tt ...", "+ 2 fakes, tt ..."
        summed = any(
            _SUM_SIDE_RE.fullmatch(low, tokens[i].end, m.start()) and _SUM_SIDE_RE.fullmatch(low, m.end(), tokens[i + 1].start)
            for m in pluses
        )
        if not (plain or summed) and pluses and not _NOT_SUM_SIDE_RE.search(low, tokens[i].end, tokens[i + 1].start):
            # other words next to the '+' ("15:58:51 + about 3:06:08"): still a sum unless a keyword says otherwise
            clock = next((t for t in tokens[i:i + 2] if t.looks_like_clock), None)
            if clock is not None and clock.role is None:
                raise _direction_ask(clock.text, False)
        if plain or summed:
            clock = next((t for t in tokens[i:i + 2] if t.looks_like_clock), None)
            if clock is None:
                continue
            if plain and clock.role in (None, "send"):
                clock.role, clock.low_conf = "send", False
            elif clock.role is None:  # "15:58:51 -> + 3:06:08", "15:58:51 | + 3:06:08": a '+' that isn't plain
                raise _direction_ask(clock.text, False)
            elif clock.role != "send":
                raise NotUnderstood(
                    f"`{clock.text} + ...` reads like a send time plus the travel time, but `{clock.text}` also "
                    f"looks like a landing time. Write `sent at {clock.text}` or `land {clock.text}`.", rescuable=True,
                )

    if pinned is not None:
        for t, role in zip(tokens, pinned_roles):
            t.role, t.conflict, t.low_conf = role, False, False
    for t in tokens if pinned is None else []:
        if t.unit:
            if t.role == "target" and t.cue is not None and not t.cue.spec.weak:
                # "eta 2h 10m", "incoming arrival 2h 10m": time left until it lands
                raise NotUnderstood(
                    f"Is `{text[t.start:t.end].strip()}` a countdown (time left until it lands)? I need the server "
                    f"time it lands, as HH:MM:SS, and YOUR travel time(s)."
                )
            t.role = "duration"
            continue
        bare = t.cue is not None and t.cue.spec.bare and t.role == "send"
        if bare and not t.looks_like_clock:
            t.role, t.cue = None, None  # "time left 0:44:43"
        elif t.role in ("target", "send") and not t.has_seconds and t.hours <= 23:
            raise NotUnderstood(
                f"`{t.text}` has no seconds, and every second counts. Write it with seconds, like `{t.text}:SS`."
            )
        elif t.role in ("target", "send") and not t.can_be_clock:
            t.role = "duration"  # e.g. "takes 25:00:00"
        elif t.role == "maybe_send" and not t.looks_like_clock:
            t.role = "duration"  # "sending troops 3:06:08 to land 19:04:59"

    if not follow_words and pinned is None:
        for t in tokens:
            if t.role == "return" and t.cue is not None and t.cue.start >= t.end:
                after = low[t.end:t.cue.start]
                cue = low[t.cue.start:t.cue.end]
                remark = "(" in after or re.search(r"\b(?:just|already)\b", after) or re.search(r"returned|came\s+back", cue)
                if remark and not _HIS_RE.search(low[max(0, t.cue.start - 25):t.cue.end]):
                    t.role, t.cue = None, None  # "(troops just returned)": a remark, not his return
    if pinned is not None:
        kind = pinned_kind
    elif (
        follow_words
        or any(t.role == "return" for t in tokens)
        or any(  # "his way home takes 9:05"
            c.role == "return" and c.spec not in _FOLLOW_SPECS
            and any(a <= c.start and c.end <= z for a, z in own_clause)
            for c in cues
        )
    ):
        kind = "follow"
    elif any(t.cue is not None and re.fullmatch(r"build\s*time|bt", low[t.cue.start:t.cue.end]) for t in tokens) or any(
        t.role == "duration" and (
            re.search(r"\b(?:build|builds|upgrade|construct)\s*:?\s*$", low[max(0, t.start - 12):t.start])
            or re.match(r"\s*(?:to\s+)?(?:build|upgrade|construct)\b", low[t.end:])
        )
        for t in tokens
    ) or (
        BUILD_SUBJECT_RE.search(kind_low)
        and not any(TROOP_RE.search(low, a, z) for t, (a, z) in zip(tokens, own_clause) if t.role not in ("target", "send"))
    ):
        kind = "build"  # "bt 0:13:50", "build 2:00:00", "takes 2:00:00 to build", "wall must be done before ..."
    elif (BUILD_RE.search(kind_low) or any(  # "ww" alone is a village too ("3:06:08 ww"): a building only when done
        m.group(0) != "ww" or re.search(r"\b(?:finish\w*|done|complete\w*|ready|lvl|level)\b", kind_low)
        for m in BUILDING_NAME_RE.finditer(kind_low)
    )) and not any(
        TROOP_RE.search(low, a, z) for a, z in own_clause
    ) and (BUILD_RE.search(kind_low) or not TROOP_RE.search(low)):
        kind = "build"
    else:
        kind = "send"
    if kind in ("send", "build") and pinned is None:
        # "nuke lands 19:04:59, my tt 3:06:08, wall bt 1:00:00": a troop row and a building row in one message
        rows = [(t, low[a:z], low[t.end:t.end + 20]) for t, (a, z) in zip(tokens, own_clause) if t.role in (None, "duration")]
        troop_rows = [t for t, before, _ in rows if _TROOP_ROW_RE.search(before)]
        build_rows = [
            t for t, before, after in rows
            if _BUILD_ROW_RE.search(before) or re.match(r"\s*(?:to\s+)?(?:build|upgrade|construct)\b", after)
            or (BUILDING_NAME_RE.search(before) and re.search(r"\b(?:takes?|taking|needs?|lvl|level)\b", before))
        ]
        if troop_rows and any(t not in troop_rows for t in build_rows):
            b = next(t for t in build_rows if t not in troop_rows)
            raise NotUnderstood(
                f"Is `{b.text}` a build time? I can't mix troops and buildings in one answer: ask me the troops "
                f"and the building in two messages."
            )
    if kind == "follow" and pinned is None and not follow_words:
        ret_rx = re.compile(rf"\b(?:{RETURN_WORDS})\b")
        for i, t in enumerate(tokens):
            a, z = own_clause[i]
            region = low[a:t.end]
            pa, pz = post_region[i]
            if not (i + 1 < n and shared[i + 1]) and ret_rx.search(low, pa, pz):
                region += " " + low[pa:pz]  # "9:05 back", "1:00:00 my def comes back"
            if not (t.role == "return" or ret_rx.search(region)):
                continue
            if (_MY_RE.search(region) or re.search(r"\b(?:def|deff|defen[cs]e|reinf\w*)\b|\w's\b", region)) and not _HIS_RE.search(region):
                raise NotUnderstood(
                    f"Whose troops come back in `{t.text}`? To hit HIS troops when they get home, write "
                    f"`follow home: he hits HH:MM:SS, his return H:MM:SS, my travel H:MM:SS`. For a cut, leave out "
                    f"your own troops' return."
                )
    building = kind == "build"
    if building and (_LEVELS_RE.search(low) or any(
            t.role in (None, "duration") and re.search(r"(?<![\w.:])(?:\d+\s*x|x\s*\d+)\s*$", low[max(0, t.start - 8):t.start])
            for t in tokens)):
        raise NotUnderstood(
            "Is that more than one level? I don't add up build times: give me the build time of the whole queue "
            "(H:MM:SS), or ask me one level at a time."
        )
    send_word = "start" if building else "send"
    land_word = "finish" if building else "landing"
    dur_word = "build" if building else "travel"

    for t in tokens:
        if t.role == "maybe_send":
            if asks_landing:
                t.role = "send"  # "sending 15:58:51 tt 3:06:08, when does it land?"
            else:
                raise _direction_ask(t.text, building)
    for t in tokens:
        if t.conflict and n == 1 and re.match(r"\s*(?:tt|travel(?:\s*time)?|trvl|bt|build\s*time)\s*[?:=]*\s*\?*\s*$", low[t.end:]):
            dangling = low[t.end:].strip(" ?:=")  # "land 19:04:59 tt ?": the travel time is what's missing
            raise NotUnderstood(
                f"I need the {'build' if dangling.startswith('b') else 'travel'} time too: "
                f"`billy {'finish' if dangling.startswith('b') else 'land'} {t.text} "
                f"{'build time' if dangling.startswith('b') else 'travel'} H:MM:SS`."
            )
        if t.conflict:
            raise NotUnderstood(
                f"I'm not sure what `{t.text}` is. Put `land`, `travel` or `sent at` right before each time "
                f"and I'll get it right.", rescuable=True,
            )

    for t in tokens:
        if t.role in ("target", "send") and (
            _COUNTDOWN_BEFORE_RE.search(low[: t.start]) or _COUNTDOWN_AFTER_CLOCK_RE.match(low[t.end:])
            or (not t.unit and not t.looks_like_clock and re.match(r"\s*(?:h|hrs?|hours?)\b", low[t.end:]))
        ):
            raise NotUnderstood(
                f"Is `{t.text}` a countdown (\"in {t.text}\")? I need the server time it lands, as HH:MM:SS."
            )
    if asks_landing and all(t.role != "send" for t in tokens) and pinned is None:
        for t in tokens:
            if t.role == "target" and t.cue is not None and (t.cue.spec.weak or t.cue.spec.noun):
                t.role = "send"  # "what will the landing be for 15:58:51"
    if not any(t.role in ("target", "send") for t in tokens):
        homes = [t for t in tokens if t.role == "return" and t.looks_like_clock]
        if len(homes) == 1 and not any(t.role is None and t.looks_like_clock for t in tokens):
            if not _HIS_RE.search(low[slice(*own_clause[tokens.index(homes[0])])]):
                raise NotUnderstood(
                    f"Whose troops get home at `{homes[0].text}`? To hit HIS troops when they get home, write "
                    f"`his troops home {homes[0].text}, my travel H:MM:SS`."
                )
            homes[0].role = "target"  # "his troops get home 18:30:00": land when they get home
            kind = "send"
            building = False
    unlabeled = [t for t in tokens if t.role is None]
    targets = [t for t in tokens if t.role == "target"]
    sends = [t for t in tokens if t.role == "send"]

    if len(sends) > 1:
        raise NotUnderstood(
            f"I see more than one {send_word} time (" + ", ".join(t.text for t in sends) + "). Give me one at a time.",
            rescuable=True,
        )
    if sends and targets:
        raise NotUnderstood(
            f"You gave me a {send_word} time (`{sends[0].text}`) and a {land_word} time (`{targets[0].text}`). "
            f"Give me one of them plus the {dur_word} time.", rescuable=True,
        )
    if asks_landing and targets and pinned is None:
        raise NotUnderstood(
            f"You asked when it {'finishes' if building else 'lands'}, but `{targets[0].text}` reads like the "
            f"{land_word} time. Give me the {send_word} time (`{send_word} at HH:MM:SS`) and the {dur_word} time.",
            rescuable=True,
        )
    if len(targets) > 1 and pinned is None and sum(t.looks_like_clock for t in targets) == 1:
        # "wave lands 19:04:59, send time for 2:14:33", "land 19:04:59, I have def at 3:06:08 and 2:14:33": next to
        # the one landing clock, a time that isn't a clock and got its role only from "send time for" or from
        # "at"/"for" after my def is a travel time (not "wave 2 at 9:05:00": that one still asks)
        def _travel_like(t: Token) -> bool:
            if t.looks_like_clock or t.cue is None:
                return False
            cue = low[t.cue.start:t.cue.end]
            if re.match(r"(?:sen[dt]|start)\w*\s+times?\s+for", cue):
                return True
            clause = low[_clause_start(low, t.cue.start):t.cue.start]
            return t.cue.spec.weak and re.fullmatch(r"at|@|for", cue) is not None and bool(
                re.search(r"\b(?:def|deff|defen[cs]e|reinf\w*|troops|army)\b", clause)
            ) and not re.search(rf"\b(?:{TARGET_WORDS}|wave|nuke|attack\w*|chiefs?)\b", clause)
        if all(_travel_like(t) for t in targets if not t.looks_like_clock):
            for t in targets:
                if not t.looks_like_clock:
                    t.role, t.cue = "duration", None
            targets = [t for t in targets if t.looks_like_clock]
    if len(targets) > 1 and len({_seconds_of(t) for t in targets}) == 1 and all(
        t.looks_like_clock and t.has_seconds for t in targets
    ):
        for t in targets[1:]:
            t.role = "same_target"  # "nuke 19:04:59 and chiefs 19:04:59": one landing second, said twice
        targets = targets[:1]
    if len(targets) > 1:
        raise NotUnderstood(
            "I see more than one landing/finish time (" + ", ".join(t.text for t in targets) + "). Give me one at a time.",
            rescuable=True,
        )

    guessed = False
    if not targets and not sends:
        clock = next((t for t in unlabeled if t.looks_like_clock), None) or next(
            (t for t in unlabeled if t.can_be_clock), None
        )
        if clock is None:
            raise NotUnderstood(_need_anchor(low, tokens, kind, building, land_word))
        unlabeled.remove(clock)
        guessed = True
        if asks_landing:
            clock.role = "send"
            sends = [clock]
        else:
            clock.role = "target"
            targets = [clock]
        if not clock.looks_like_clock:
            raise _direction_ask(clock.text, building)
    anchor = sends[0] if sends else targets[0]
    if (targets and not building and anchor.can_be_clock and not anchor.looks_like_clock and anchor.cue is not None
            and (anchor.cue.spec.noun or _INCOMING_CUE_RE.search(low, anchor.cue.start, anchor.cue.end))):
        raise NotUnderstood(  # "incoming 2:14:33": the rally point shows "in 2:14:33" for an incoming attack
            f"Is `{anchor.text}` the server time it lands (`0{anchor.text}`), or a countdown (time left until it lands)? "
            f"Write the landing time with two-digit hours, e.g. `land 0{anchor.text}`."
        )
    if targets and not building:  # a building done "before the attack X" may finish at X: buildings resolve first
        before_clock = low[_clause_start(low, anchor.start):anchor.start]
        if _RELATIONAL_RE.search(before_clock):
            raise NotUnderstood(
                f"Should it land exactly at `{anchor.text}`, or a second before/after it? Give me the exact "
                f"landing second, e.g. `land {anchor.text}`."
            )
    if (targets or sends) and not guessed and not building and pinned is None and anchor.cue is not None:
        lead = low[_clause_start(low, anchor.start):anchor.start]  # "my scouts land ", "my scouts left "
        own = _MY_RE.search(lead) and not _HIS_RE.search(lead)
        other = _OTHER_TROOPS_RE.search(lead)
        if (own or other) and not re.search(r"\b(?:def|deff|defen[cs]e|reinf\w*)\b", lead):
            rest = low[anchor.end:]
            then_send = _SEQUENCE_RE.search(rest) and _SEQ_SEND_RE.search(rest)
            if then_send or ((own or sends) and other and re.search(
                    r"\b(?:def|deff|defen[cs]e|reinf\w*|troops|nuke|off|army|chiefs?)\b", rest)):
                what = other.group(0) if other else "troops"
                whose = "your" if own else "his" if _HIS_RE.search(lead) else "the"
                if sends:
                    raise NotUnderstood(
                        f"Is `{anchor.text}` when {whose} {what} left, or when you send the troops? I only work with "
                        f"the troops you send: write `sent at {anchor.text}` if they leave then, or `land HH:MM:SS` "
                        f"with the second they must land.",
                        rescuable=True,
                    )
                raise NotUnderstood(
                    f"Is `{anchor.text}` when {whose} {what} land, or when the troops you send must land? Write "
                    f"`land {anchor.text}` if they must land then, or `sent at {anchor.text}` if that's when you send.",
                    rescuable=True,
                )
    his_send = sends and kind != "follow" and re.search(
        r"\b(?:enemy|enemies|he|his|they|their|attacker\w*)\b", low[slice(*own_clause[tokens.index(anchor)])]
    )
    mine = [t for t in tokens if t is not anchor and _MY_RE.search(low[slice(*own_clause[tokens.index(t)])])]
    if his_send and (mine or sum(t is not anchor for t in tokens) > 1):
        raise NotUnderstood(
            f"Is `{anchor.text}` HIS send time? I need the time his attack LANDS (`land {anchor.text}` if that's it), "
            f"or your own send time."
        )

    if any(t.has_seconds for t in tokens if t is not anchor):
        for t in unlabeled:
            if not t.has_seconds:
                raise NotUnderstood(
                    f"What is `{t.text}`? Write travel times as H:MM:SS (e.g. `0:{t.text}`) and clock times "
                    f"with seconds (`{t.text}:SS`)."
                )
    leftover = [t for t in unlabeled if t.looks_like_clock]
    if leftover:
        x = leftover[0].text
        raise NotUnderstood(
            f"Is `{x}` a {send_word if sends else land_word} time or a {dur_word} time? "
            f"Put `{'build time' if building else 'travel'}` before {dur_word} times and I'll get it right.",
            rescuable=True,
        )
    clocky = [t for t in tokens if t.role in ("duration", "return") and t.looks_like_clock]
    if clocky and not anchor.looks_like_clock and pinned is None:
        raise NotUnderstood(
            f"`{anchor.text}` looks like a {dur_word} time and `{clocky[0].text}` like a clock. Which is which? "
            f"Put `land` before the {land_word} time and `{'build time' if building else 'travel'}` before "
            f"{dur_word} times.", rescuable=True,
        )

    if kind == "follow":
        if sends:
            raise NotUnderstood(
                "For a follow-home I work out your send time myself. I need three times: when he hits, "
                "his return time, and your travel time. "
                "E.g. `billy follow home: he hits 16:41:06, return 9:05, my travel 7:29`"
            )
        owned = set()
        for t in tokens if pinned is None else []:
            if t is anchor:
                continue
            i = tokens.index(t)
            a, z = own_clause[i]
            before = [(m.end(), "his") for m in _HIS_RE.finditer(low, a, z)] + [
                (m.end(), "my") for m in _MY_RE.finditer(low, a, z)
            ]
            pa, pz = post_region[i]
            if i + 1 < n and shared[i + 1]:
                pz = pa  # no break: the words after this time are the next time's prefix
            after = [(m.start(), "his") for m in _HIS_RE.finditer(low, pa, pz)] + [
                (m.start(), "my") for m in _MY_RE.finditer(low, pa, pz)
            ]
            near = []
            if before:
                end, who = max(before)
                near.append((t.start - end, who))
            if after:
                start, who = min(after)
                near.append((start - t.end, who))
            if near:
                who = min(near)[1]  # the closest owner word: "9:05 back, 7:29 mine when his troops get home"
                t.role = "return" if who == "his" else "duration"
                owned.add(id(t))
        unlabeled = [t for t in tokens if t.role is None]
        if not follow_words and pinned is None and any(
            _label(text[slice(*own_clause[tokens.index(t)])]) for t in unlabeled
        ):
            raise NotUnderstood(  # "land 19:04:59 / Return 3:06:08 / Stay 2:14:33": a village called Return?
                "Which of these is HIS return time and which is YOUR travel time? Write `follow home: he hits HH:MM:SS, "
                "his return 9:05, my travel 7:29`, or put `travel` before your travel times."
            )
        returns = [t for t in tokens if t.role == "return"]
        durs = [t for t in tokens if t.role == "duration"]
        if not returns and not unlabeled and len(durs) == 2:
            # "his way home takes 9:05, mine takes 7:29": the one with a return phrase in its clause
            ret_rx = re.compile(rf"\b(?:{RETURN_WORDS}|home|back)\b")
            free = [t for t in durs if id(t) not in owned]  # "my return 2:14:33" is never HIS return
            homey = [t for t, (a, z) in zip(tokens, pre_region) if t in free and ret_rx.search(low[a:z])]
            homey += [t for t, (a, z) in zip(tokens, post_region) if t in free and t not in homey and ret_rx.search(low[a:z])]
            if len(homey) == 1:
                homey[0].role = "return"
                returns = homey
        if not returns and unlabeled:
            labelled = [t for t in tokens if t is not anchor and _label(text[slice(*own_clause[tokens.index(t)])])]
            if len(labelled) >= 2:
                raise NotUnderstood(
                    "Which of these is HIS return time and which is YOUR travel time? Write `his return 9:05, "
                    "my travel 7:29` and I'll do the rest."
                )
            bare = [
                t for t in unlabeled
                if not _label(text[slice(*own_clause[tokens.index(t)])]) and not _label(text[slice(*post_region[tokens.index(t)])])
            ]
            r = bare[0] if len(bare) == 1 else unlabeled[0]
            unlabeled.remove(r)
            r.role = "return"
            returns = [r]
        for t in unlabeled:
            t.role = "duration"
        durs = [t for t in tokens if t.role == "duration"]
        if len(returns) != 1 or len(durs) != 1:
            raise NotUnderstood(
                "For a follow-home I need three times: when he hits, his return time, and your travel time. "
                "E.g. `billy follow home: he hits 16:41:06, return 9:05, my travel 7:29`"
            )
        if returns[0].looks_like_clock:
            raise NotUnderstood(
                f"Is `{returns[0].text}` the time his troops are home? Give me his return TRAVEL time instead "
                f"(e.g. `return 9:05`), and I'll do the rest."
            )
        if guessed:
            _check_words(low, cues, tokens, kind, [], guessed, building)
        return Request("follow", target=anchor.text, his_return=returns[0].text, durations=[("", durs[0].text)])

    for t in unlabeled:
        t.role = "duration"
    durs = [t for t in tokens if t.role == "duration"]
    if not durs:
        lead = ("start at" if building else "sent at") if sends else ("finish" if building else "land")
        raise NotUnderstood(
            f"I need the {dur_word} time too: `billy {lead} {anchor.text} {'build time' if building else 'travel'} H:MM:SS`."
        )
    rows_in = [text[a:z].strip() for a, z, remark in scan.skipped_in if not remark and not re.fullmatch(
        r"[\s(\[,;:-]*(?:(?:it|that|which|they|so)\s+)?(?:lands?|hits?|arrives?|impacts?|is|=)?\s*in"
        r"(?:\s+(?:like|about|approx\w*|around|roughly|ca\.?))?\s*", low[anchor.end:a])]  # "19:04:59 (in 2h 10m)"
    if rows_in:  # "cap 1h 5m, v2 in 45m": a village's travel time, or a countdown? Never silently dropped
        raise NotUnderstood(
            f"Is `in {rows_in[0]}` a countdown, or a village's {dur_word} time? Write {dur_word} times as H:MM:SS with "
            f"a village name before each one, and leave countdowns out."
        )
    clock_format = [t for t in durs if not t.unit]
    for t in durs:
        if len(durs) > 1 and _seconds_of(t) < 60 and (t.unit or not building):
            raise NotUnderstood(  # "i need 2 sec to click", "send 4 waves, 1 sec gap"
                f"What is `{text[t.start:t.end].strip()}`? If it's a {dur_word} time, write it as H:MM:SS (`{t.text}`). "
                f"I can't add or take off seconds: give me the exact times."
            )
        if re.search(r"\(\s*$", low[: t.start]) and re.match(r"\s*(?:h|hrs?)?\.?\s*(?:away|left|remaining)?\s*\)", low[t.end:]):
            if any(x.role == "target" and x.end <= t.start and not low[x.end:t.start].strip(" (") for x in tokens):
                raise NotUnderstood(
                    f"Is `{t.text}` a countdown (time left until it lands)? I only need the landing time and "
                    f"YOUR {dur_word} time(s), so leave the countdown out."
                )
    for t in durs:
        prep = re.match(
            r"\s*(?:to|for)\s+(?:get\s+(?:ready|online|on|up|home)|log\w*|prep\w*|wake\w*|click\w*|be\s+(?:online|ready|on|home)"
            r"|come\s+online|sleep\w*|eat\w*|shower|organi[sz]\w*|coordinat\w*|plan\w*|react\w*|respond\w*|decid\w*|think)\b",
            low[t.end:])
        a = own_clause[tokens.index(t)][0]
        pre = low[a:t.start]
        if not prep and len(durs) > 1 and (  # "how long is 2:10:15 in minutes?": a question about the time itself
                re.search(r"\bhow\s+(?:long|much)\s+(?:is|are)\s*$", pre)
                or re.match(r"\s*in\s+(?:min\w*|sec\w*|hours?|hrs?)\b", low[t.end:])):
            prep = True
        if not prep and len(durs) > 1 and re.search(  # "i'm online for 2h", "im at work for 4h", "my shift is 1:00:00"
                r"\b(?:online|offline|afk|brb|gone|work|working|sleep\w*|asleep|bed|school|class|busy|shift|meeting|dinner|lunch"
                r"|gym|available|free)\b", pre) and not re.search(
                r"\b(?:tt|travel\w*|trvl|takes?|took|from|away|arriv\w*|lands?|return\w*|back|home|vill\w*)\b", pre):
            prep = True
        if prep:
            raise NotUnderstood(  # "i need 1:00:00 to get ready", "i have 1:00:00 to prepare"
                f"What is `{text[t.start:t.end].strip()}`? I only need the landing time and YOUR {dur_word} time(s) (H:MM:SS)."
            )
    for t in durs:
        cd_after = _COUNTDOWN_AFTER_RE.match(low[t.end:])
        if cd_after and re.search(r"\bout$", cd_after.group(0)) and _MY_RE.search(low[slice(*own_clause[tokens.index(t)])]):
            cd_after = None  # "im 3:06:08 out", "my def is 2:14:33 out": my distance to him
        marked = (
            cd_after
            or _COUNTDOWN_WORD_RE.search(low[slice(*own_clause[tokens.index(t)])])
            or (
                (len(durs) > 1 or targets)
                and (
                    _COUNTDOWN_BEFORE_RE.search(low[: t.start])
                    or (t.cue is not None and re.search(r"\sin$", low[t.cue.start:t.cue.end]))
                )
            )
        )
        if marked:
            raise NotUnderstood(
                f"Is `{t.text}` a countdown (time left until it lands)? I only need the landing time and "
                f"YOUR {dur_word} time(s), so leave the countdown out."
            )
    for t in durs:  # after the countdown checks: "2h14m33s left" says what it is
        soft_cue = t.cue is None or not re.fullmatch(
            r"(?:my\s+)?(?:travel\w*|trvl|trav|tvl|tts?|duration|build\s*time|bt)", low[t.cue.start:t.cue.end].strip()
        )
        if t.unit and len(durs) > 1 and (soft_cue and clock_format or not text[t.start].isdigit()):
            raise NotUnderstood(
                f"What is `{text[t.start:t.end].strip()}`? If it's a travel time, write it as H:MM:SS (`{t.text}`)."
            )
    # the landing's own words when they say it is his ("his chiefs land 19:04:59", "incoming 19:04:59")
    k = tokens.index(anchor)
    his_landing = low[own_clause[k][0]:anchor.start] + " " + low[slice(*post_region[k])]
    if not (re.search(r"\b(?:enemy|enemies|enemy's|incoming\w*|incs?|attacker\w*)\b", his_landing) or _HIS_RE.search(his_landing)):
        his_landing = ""
    for t in durs:
        i = tokens.index(t)
        a, z = own_clause[i]
        after_own = "" if i + 1 < n and shared[i + 1] else low[slice(*post_region[i])]
        his_after = _HIS_DUR_AFTER_RE.match(after_own)
        if his_after and re.match(r"\s*(?:away\s+|out\s+)?(?:for|from)\b", after_own) and _MY_RE.search(low[a:z]):
            his_after = None  # "i'm 3:06:08 away from him": my travel to him (not "he is 2h away")
        if not (his_after or _MY_RE.search(low[a:z])) and his_landing:
            nouns = {w.rstrip("s") for w in _ATTACK_NOUN_RE.findall(his_landing)}
            his_after = (
                any(w.rstrip("s") in nouns for w in _ATTACK_NOUN_RE.findall(low, a, z))  # "his chiefs land X, chiefs take 2h"
                or (re.search(r"\bfrom\s+(?:a|an|his|her|their|that|the\s+enemy'?s?)\s+(?:vill\w*|village|city)\b", low[a:z])
                    and re.match(r"\s*away\b", after_own))  # "incoming X from a vill 2:10:15 away"
            )
        if not (his_after or _MY_RE.search(low[a:z])) and len(durs) > 1 and re.search(
                r"\bthe\s+(?:attack|atk|nuke|incoming|inc|enemy|hit)s?\s+(?:takes?|took|needs?|needed|is|was|travel\w*|tt)\s*$",
                low[a:z]):
            his_after = True  # "A12 3:06:08, B07 2:10:15, the attack takes 1:00:00": the attack's own travel time?
        if _HIS_DUR_BEFORE_RE.search(low[a:z]) or his_after:
            raise NotUnderstood(
                f"Is `{t.text}` HIS travel time? I need YOUR {dur_word} time (`my travel {t.text}`). "
                f"For hitting his troops when they get home, use `follow home: ...`."
            )

    # Labels for lists: before each time, or after it, whichever side the whole list uses.
    label_spans: list[tuple[int, int]] = []
    multi = len(durs) > 1
    if multi:
        # masked text (questions etc. blanked), but with place names and mentions kept: they are labels
        keep = name_spans + mention_spans
        src = "".join(
            c if (lc != " " or c.isspace() or any(a <= k < z for a, z in keep)) else " "
            for k, (c, lc) in enumerate(zip(text, low))
        )
        segment_of: dict[int, str] = {}
        for t in durs[1:]:
            i = tokens.index(t)
            if _ROW_CORRECTION_RE.search(src, tokens[i - 1].end, t.start):
                raise NotUnderstood(  # "B07 2:10:15 no wait B07 2:10:16": is the first B07 row still meant?
                    f"I see a correction next to `{t.text}`, and I can't tell which rows count. Edit your message so it "
                    f"only has the right times, and I'll update my answer."
                )
        lines = [text.count("\n", 0, t.start) for t in durs]
        if len(set(lines)) == len(durs):
            # one time per line: the label is the rest of that line ("3:06:08 - A12", "Kalle 3:06:08")
            for t in durs:
                i = tokens.index(t)
                a = max(text.rfind("\n", 0, t.start) + 1, tokens[i - 1].end if i else 0)
                nl = text.find("\n", t.end)
                z = min(nl if nl >= 0 else len(text), tokens[i + 1].start if i + 1 < n else len(text))
                if _LIST_CORRECTION_RE.match(src[a:t.start]):
                    raise NotUnderstood(  # "A12 3:06:08 / no wait B07 2:10:15": is the A12 row still meant?
                        f"I see a correction next to `{t.text}`, and I can't tell which rows count. Edit your message so it "
                        f"only has the right times, and I'll update my answer."
                    )
                segment_of[id(t)] = src[a:t.start] + " " + src[t.end:z]
                # a remark after the time ("B07 2:10:15 in the same second", "A12 3:06:08 (20 cats)", "Ann 3:06:08 from
                # cap") doesn't name the row when the words before it do; "Bob 3:06:08 - 2 nukes" is "Bob 2 nukes"
                remark = re.match(r"\s*(?:[(\[]|(?:in|at|on|by|for|with|within|from|until|till|before|after)\b)", src[t.end:z])
                t.label = (remark and _label(src[a:t.start])) or _label(segment_of[id(t)])
                if t.label:
                    label_spans.append((a, z))
        else:
            spans_b, spans_a = [], []
            for t in durs:
                i = tokens.index(t)
                gs = tokens[i - 1].end if i else 0
                ge = tokens[i + 1].start if i + 1 < n else len(text)
                lb = [
                    m.end() for m in _LABEL_BREAK_RE.finditer(src, gs, t.start)
                    if not (m.group(0) == ":" and not src[m.end():t.start].strip())
                ]
                la = [m.start() for m in _LABEL_BREAK_RE.finditer(src, t.end, ge)]
                spans_b.append((lb[-1] if lb else gs, t.start))
                spans_a.append((t.end, la[0] if la else ge))
            before = [_label(src[a:z]) for a, z in spans_b]
            after = [_label(src[a:z]) for a, z in spans_a]
            use_after = sum(map(bool, after)) > sum(map(bool, before))
            if not use_after and before[0] and not any(before[1:]) and not any(after):
                before = [""] * len(before)  # only the first row "labelled": intro text, not a village
            for t, lb, la, sb, sa in zip(durs, before, after, spans_b, spans_a):
                t.label = la if use_after else lb
                segment_of[id(t)] = src[slice(*(sa if use_after else sb))]
                if t.label:
                    label_spans.append(sa if use_after else sb)
        labels = [t.label for t in durs]
        for t in durs:
            if t.label and labels.count(t.label) > 1:
                if t.start and text[t.start - 1].isalpha():
                    # "v1:45:00 / v2:30:00": the rows v1 and v2 with 45:00 and 30:00, or v with 1:45:00 and 2:30:00?
                    raise _glued_label_ask(re.search(r"[^\W\d_]*$", text[:t.start]).group(0) + t.text)
                t.label = _label(segment_of[id(t)], full=True) or t.label  # "nuke A12" / "chiefs A12"

    if multi and pinned is None:
        def _owned(t: Token) -> bool:
            a, z = own_clause[tokens.index(t)]
            seg = re.sub(r"\b(?:give|tell|ping|remind|warn|alert|let|show|wake|send|dm|text)\s+me\b", " ", low[a:z])
            return bool(_MY_RE.search(seg) or re.fullmatch(r"(?i)me|mine|myself", t.label or ""))
        mine = [t for t in durs if _owned(t)]
        # a bare "tt 2:10:15" is his only when the landing is his attack's ("incoming 19:04:59, travel 2:10:15")
        his_anchor = re.search(r"\b(?:he|his|they|their|enemy|enemies|enemy's|incoming\w*|incs?|attack\w*|atk|nukes?)\b",
                               low[_clause_start(low, anchor.start):anchor.end])
        for k, t in enumerate(durs if mine else []):
            if t in mine:
                continue
            if k and durs[k - 1] in mine and re.fullmatch(r"\s*+(?:,|&|/|and|,\s*and)?\s*+", low[durs[k - 1].end:t.start]):
                mine.append(t)  # "my def tt 2:14:33 and 3:06:08": the second one is mine too
                continue
            a, z = own_clause[tokens.index(t)]
            bare = not re.sub(
                r"\b(?:tt|travel\w*|trvl|tvl|trav|takes?|took|taking|duration|away|is|are|was|with|and|from|the|a|an|of|in"
                r"|for|time|times|needs?|about|approx\w*|around|exactly)\b|[^a-z0-9]", "", low[a:z]) and not t.label
            seg = (low[a:z] + " " + t.label).lower()
            if (bare and his_anchor) or re.search(r"\b(?:incoming\w*|incs?|it|duration|attacker\w*|enemy|enemies)\b", seg) or (
                    re.search(r"\b(?:attack\w*|atk|nukes?)\b", seg)  # "nuke tt 2:00:00", not a list row "nuke 3:06:08"
                    and re.search(r"\b(?:tt|travel\w*|trvl|takes?|took|needs?|lands?|landing|hits?|arriv\w*|away)\b", seg)):
                raise NotUnderstood(
                    f"Is `{t.text}` your {dur_word} time too, or HIS? I need only YOUR {dur_word} time(s): write a "
                    f"village name before each one, and leave his times out."
                )
    low_conf = guessed or anchor.low_conf
    if low_conf:
        _check_words(low, cues, tokens, kind, label_spans, guessed, building)

    durations = [(t.label if multi else "", t.text) for t in durs]
    if sends:
        past = _SENT_PAST_RE.search(low[slice(*own_clause[tokens.index(anchor)])])
        return Request(kind, sent=anchor.text, durations=durations, sent_past=bool(past))
    return Request(kind, target=anchor.text, durations=durations)


def _need_anchor(low: str, tokens: list[Token], kind: str, building: bool, land_word: str) -> str:
    """'I need the landing time too': with a command the player can copy, built from the right time
    (a travel/build time, never a countdown like 'in 0:50:00' or his return time)."""

    def countdown(t: Token) -> bool:
        return bool(_COUNTDOWN_BEFORE_RE.search(low[: t.start]) or _COUNTDOWN_AFTER_RE.match(low[t.end:]))

    durs = [t for t in tokens if t.role == "duration" and not countdown(t)]
    mine = next((t for t in durs if t.cue is not None), None) or (durs[0] if durs else None)
    my = mine.text if mine else "H:MM:SS"
    if kind == "follow":
        ret = next((t.text for t in tokens if t.role == "return" and not countdown(t)), "H:MM:SS")
        return (
            f"I need the time he hits too, with seconds: "
            f"`billy follow home: he hits HH:MM:SS, return {ret}, my travel {my}`."
        )
    return (
        f"I need the {land_word} time too, with seconds: "
        f"`billy {'finish' if building else 'land'} HH:MM:SS {'build time' if building else 'travel'} {my}`."
    )


def _check_words(low, cues, tokens, kind, label_spans, guessed, building) -> None:
    """The landing/send time was guessed (or only 'at' said so): every other word must be understood."""
    used = [t.cue for t in tokens if t.cue is not None and t.cue.role == t.role]
    spans = [(c.start, c.end) for c in used] + label_spans
    known = NEUTRAL | _KIND_WORDS.get(kind, set())
    anchor = next(t for t in tokens if t.role in ("target", "send"))
    for m in _WORD_RE.finditer(low):
        w = m.group(0).strip("'-")
        if w in known or any(a <= m.start() and m.end() <= z for a, z in spans):
            continue
        if any(t.start <= m.start() < t.end for t in tokens):
            continue
        raise _direction_ask(anchor.text, building)
