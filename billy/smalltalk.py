"""Billy's small talk. Only used when a message has no times in it.

Each topic: (regex on the lowercased text after "billy", list of replies).
{name} is replaced by the author's display name. Billy avoids giving the same
reply twice in a row for a topic.
"""

from __future__ import annotations

import random
import re

TOPICS: list[tuple[str, str, list[str]]] = [
    ("morning", r"^(good\s*)?morning|^gm\b|^mornin", [
        "Good morning, {name}! ☀️ Coffee first, farms second.",
        "Morning {name}! Did the night shift survive? Check those reports.",
        "Good morning! 🌅 Fresh day, fresh crop, fresh targets.",
        "Rise and shine, {name}. The rally point awaits.",
        "Morning! Hope you woke up to more troops than you went to bed with.",
    ]),
    ("night", r"^(good\s*)?night|^gn\b|^nighty|^sleep|^going to (bed|sleep)", [
        "Good night, {name}! 🌙 Don't forget to queue something long.",
        "Sleep well {name}. I'll keep an eye on things. Well, I'll keep an eye on Discord.",
        "Night night! May your incomings be fakes and your crop stay positive.",
        "Good night! 😴 Leave the hero at home, just in case.",
        "Sweet dreams, {name}. Duals: the night shift is yours.",
    ]),
    ("afternoon", r"^good\s*(afternoon|evening|day)", [
        "And a good one to you too, {name}! 👋",
        "Hey {name}! Perfect time for a celebration and a round of farms.",
        "Good to see you, {name}. What are we planning?",
    ]),
    ("hello", r"^(hi|hey+|hello|hallo|hiya|yo|sup|howdy|greetings|hej|tjena|tja|hola|what'?s up|wassup)\b", [
        "Hi {name}! 👋",
        "Hey {name}! What are we sending today?",
        "Hello there, {name}! Need a send time?",
        "Yo {name}! Billy reporting for duty. 🫡",
        "Hey hey {name}! Ready when you are.",
        "Greetings, commander {name}.",
        "Hi! Got a landing time for me? I love landing times.",
    ]),
    ("howareyou", r"^how( are|'?re| r) (you|u)|^how'?s it going|^how do you do|^you (ok|good|alright)", [
        "Running at 100%, {name}! No crashes, no downtime, no complaints. You?",
        "Never better. My clock is synced and my maths is triple-checked. 😎",
        "Living the dream on a server in the EU. How about you, {name}?",
        "Good! Quiet day. Too quiet. Someone's probably sending chiefs.",
    ]),
    ("thanks", r"^(thanks?|thx|ty|tack|cheers|much appreciated|thank (you|u))", [
        "Anytime, {name}! 🫡",
        "You're welcome! Now go land it on the second.",
        "No problem! That's what I'm here for.",
        "Happy to help, {name}. Send me the report afterwards, I like happy endings.",
    ]),
    ("goodbot", r"^(good|nice|great|smart|best) (bot|boy|job|work)|^(well done|nice one|you'?re (the best|awesome|great))", [
        "😊 Thank you, {name}! *happy bot noises*",
        "I try my best. Mostly I just subtract numbers really well.",
        "Aww. Tell the others, maybe they'll stop sending at the wrong second.",
        "Thanks! I'd blush, but I'm a Python script.",
    ]),
    ("badbot", r"^(bad|dumb|stupid|useless) (bot|boy)|^you suck|^(fuck|screw) you|^shut up", [
        "😢 I'll do better. Unless it was your typo. Was it your typo?",
        "Harsh, {name}. I'm still sending you correct times though.",
        "Noted. Filed under 'feedback', subfolder 'ignored'. 😇",
        "Ouch. Remember who calculates your send times, {name}...",
    ]),
    ("sorry", r"^(sorry|my bad|oops|apologies)", [
        "No worries, {name}! 🤗",
        "All forgiven. Unless you sent at the wrong second. Then we need to talk.",
        "It's fine! Happens to the best of us.",
    ]),
    ("whoareyou", r"^(who|what) (are|r) (you|u)|^introduce yourself|^what can you do", [
        "I'm Billy! 🤖 The DREAM TEAM's timing bot. Give me a landing time and a travel time "
        "and I'll tell you when to send, to the exact second. Try `billy help`.",
        "Billy, at your service. I do send times, build starts and follow-homes, all in server time. "
        "`billy help` shows the rest.",
    ]),
    ("alive", r"^(are )?(you|u) (there|alive|awake|online|up)|^anyone (there|home)|^wake up", [
        "Here! Always here. 🫡",
        "Wide awake, {name}. I don't sleep, I just wait for landing times.",
        "Present! What do you need?",
    ]),
    ("bye", r"^(bye|goodbye|cya|see (you|ya)|later|ttyl|hej då|ciao|adios)", [
        "Bye {name}! 👋",
        "See you later, {name}! Don't forget your hero.",
        "Later! I'll hold the fort. Well, the Discord.",
    ]),
    ("luck", r"^(good luck|gl|wish (me|us) luck)", [
        "Good luck, {name}! 🍀 Land it on the second.",
        "You don't need luck, you have me. But 🍀 anyway!",
        "May the RNG gods favour your rams. 🍀",
    ]),
    ("gg", r"^(gg|good game|we did it|we won|victory|nailed it|landed it)", [
        "GG! 🎉 Textbook.",
        "Let's goooo! 🥳 Another one for the history books.",
        "Beautiful. I'd frame that battle report.",
        "GG WP {name}! 🏆",
    ]),
    ("hype", r"^(let'?s go|lets go|hype|motivate|pump (me|us) up|war time|it'?s time)", [
        "LET'S GOOO! ⚔️ Waves ready, clocks synced!",
        "Sharpen the axes, oil the rams, synchronise the watches! 🔥",
        "Today we cut waves and take names. ⚔️",
        "Heroes ready? Troops fed? Then GO! 🚀",
    ]),
    ("love", r"^(i )?(love|luv|<3) (you|u)|^marry me", [
        "❤️ I love you too, {name}. In a strictly professional, timing-related way.",
        "Aww 🥰 You're my favourite. Don't tell the others.",
        "My heart belongs to precise arithmetic. But you're a close second. 💕",
    ]),
    ("joke", r"\b(joke|funny|make me laugh)\b", [
        "Why did the Teuton bring a ladder? He heard the wall was level 20. 🪜",
        "My clubswingers asked for a raise. I gave them a raid instead.",
        "Knock knock. Who's there? Catapults. Catapults wh... *your granary was*.",
        "How many Gauls does it take to change a lightbulb? None, they just trap the darkness.",
        "I told a chief a joke about loyalty. It went down by about 25%.",
        "Natars called. They want their artifacts back.",
        "Why don't Roman players ever relax? They're always building two things at once.",
        "My crop is like my sense of humour: slightly negative, but I keep going.",
    ]),
    ("coin", r"\b(flip|toss) (a )?coin\b|^coin\b", [
        "🪙 Heads!",
        "🪙 Tails!",
    ]),
    ("dice", r"\broll\b|\bdice\b|\bd6\b", []),  # handled in code
    ("bored", r"^(i'?m |im )?bored|^nothing to do", [
        "Bored? Go farm something. 🐄",
        "Perfect time to check those inactive villages, {name}.",
        "Bored? The NPC merchant never sleeps. Neither do I.",
    ]),
    ("coffee", r"\b(coffee|beer|drink|fika)\b", [
        "☕ One for you, {name}. Bots don't drink, more for you.",
        "🍺 Cheers! (Not before landing times though.)",
        "Fika break approved. ☕🍪 Back in 15?",
    ]),
]

EIGHT_BALL = [
    "Yes. Send it. ⚔️",
    "Absolutely, {name}.",
    "My sources say no. My sources are a random number. 🎲",
    "Hmm... ask again after a celebration.",
    "Definitely not. Keep your troops home.",
    "Signs point to yes.",
    "Only if you land it on the second.",
    "Doubtful. Very doubtful.",
    "The rally point says yes.",
    "Fakes. It's all fakes. Probably.",
]
_EIGHT_BALL_RE = re.compile(r"^(should|will|is|are|can|do|does|did|would|could|am)\b.*\?\s*$")

_COMPILED = [(key, re.compile(pattern), replies) for key, pattern, replies in TOPICS]
_last: dict[str, str] = {}


def _pick(key: str, replies: list[str]) -> str:
    options = [r for r in replies if r != _last.get(key)] or replies
    choice = random.choice(options)
    _last[key] = choice
    return choice


def chat(text: str, name: str) -> str | None:
    """Return a small-talk reply, or None if this isn't small talk."""
    low = text.lower().strip(" !.,")
    for key, rx, replies in _COMPILED:
        if rx.search(low):
            if key == "dice":
                return f"🎲 You rolled a **{random.randint(1, 6)}**!"
            return _pick(key, replies).format(name=name)
    if _EIGHT_BALL_RE.match(low):
        return "🎱 " + _pick("8ball", EIGHT_BALL).format(name=name)
    return None
