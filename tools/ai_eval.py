"""Run hunt-corpus messages through the real AI reading, to see what it changes (a dev tool that COSTS MONEY).

Usage:
  python3 tools/ai_eval.py                        (says what it would do and the estimated cost, then stops)
  python3 tools/ai_eval.py --yes                  (runs it: needs ANTHROPIC_API_KEY and the anthropic package)
Options:
  --limit N        at most N messages (default 100)
  --only KIND      only cases whose corpus baseline is KIND: OK, ASK, WRONG, ANS_WHEN_ASK, LABEL, OTHER (default all)
  --match REGEX    only messages matching REGEX
  --max-usd X      stop calling the API once X dollars are spent (default 5)
  --model M        the first reader: haiku, sonnet or opus (default sonnet); the second opinion is Opus (Sonnet
                   when the first reader is Opus), as in the bot

Each timing message in tests/corpus/hunt_cases.jsonl that the AI would look at (the rules' answer is
double-checked, or the rules' ask may be rescued) goes through router.finish() with the real AI, exactly as in
the bot (the same deadline for a whole check, the same circuit breaker). It prints every case whose result changed
against the rules alone (OK / ASK / WRONG ... as in tests/corpus_eval.py), a summary with how many checks hit the
deadline, and what the calls cost. It stops early when the budget is used up or the breaker opens (the API kept
failing). Commands, reminders and chat are skipped. The tests never run this.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import corpus_eval  # noqa: E402

from billy import ai as aimod  # noqa: E402
from billy import ai_prompts  # noqa: E402
from billy.router import (  # noqa: E402
    CHECK_TIMEOUT_NOTE, RESCUE_TIMEOUT_NOTE, Prepared, _could_rescue, finish, prepare, rules_reply,
)
from billy.store import Store  # noqa: E402

# rough guesses for the estimate: output tokens (thinking included) per call, characters per token
OUT_TOKENS = {aimod.HAIKU: 1500, aimod.SONNET: 2500, aimod.OPUS: 4000}
CHARS_PER_TOKEN = 3.5


def cases(args: argparse.Namespace) -> list[tuple[dict, str, Prepared]]:
    """(case, text, what the rules read) for the corpus messages the AI would look at."""
    out = []
    for c in corpus_eval.load():
        if args.only and c.get("baseline") != args.only:
            continue
        if args.match and not re.search(args.match, c["msg"], re.IGNORECASE):
            continue
        m = corpus_eval.TRIGGER.match(c["msg"])
        text = m.group(1) if m else c["msg"]
        p = prepare(text, corpus_eval.ctx())
        if p.mode == "check" or (p.mode == "rescue" and _could_rescue(p.tokens)):  # what finish() asks about
            out.append((c, text, p))
        if len(out) >= args.limit:
            break
    return out


def estimate(todo: list[tuple[dict, str, Prepared]], first: str) -> tuple[float, float]:
    """(the first reader only, at most: the second opinion asked every time) in dollars."""
    system = len(ai_prompts.EXTRACT_SYSTEM) / CHARS_PER_TOKEN
    totals = []
    for models in ((first,), (first, aimod.second_opinion(first))):
        dollars = 0.0
        for model in models:
            price = aimod.price_of(model)
            dollars += system * price.cache_write / 1e6  # the first call writes the cached system prompt
            for _, _, p in todo:
                user = len(aimod.mark_tokens(p.norm, p.tokens)) / CHARS_PER_TOKEN
                dollars += (user * price.input + system * price.cache_read + OUT_TOKENS[model] * price.output) / 1e6
        totals.append(dollars)
    return totals[0], totals[1]


async def evaluate(todo: list[tuple[dict, str, Prepared]], ai: aimod.AI) -> None:
    before, after = Counter(), Counter()
    late = 0  # checks (and rescues) that hit the deadline
    for i, (c, text, p) in enumerate(todo, 1):
        ctx = corpus_eval.ctx()
        rules = corpus_eval.evaluate(c["exp"], corpus_eval.parse(rules_reply(p, ctx)))
        if not ai.available():
            print(f"stopped after {i - 1} messages: {ai.paused() or ai.breaker_note() or 'the AI is unavailable'}")
            break
        reply = await finish(p, ctx, ai)
        late += reply.text.endswith((CHECK_TIMEOUT_NOTE, RESCUE_TIMEOUT_NOTE))
        got = corpus_eval.evaluate(c["exp"], corpus_eval.parse(reply))
        before[rules] += 1
        after[got] += 1
        if got != rules:
            print(f"[{i}] {rules} -> {got} ({p.mode}): {c['msg'][:120]!r}")
            print("    " + reply.text.replace("\n", "\n    ")[:600])
    print("rules only:", dict(before))
    print("with AI:   ", dict(after))
    print(f"hit the deadline: {late} of {sum(before.values())} ({aimod.CHECK_DEADLINE:g} s for a whole check, "
          f"{aimod.URGENT_DEADLINE:g} s with a send due within {aimod.URGENT_WINDOW // 60} min)")
    cost, calls = ai.store.ai_spend(0)
    failed = ai.store.db.execute("SELECT COUNT(*) FROM ai_usage WHERE ok = 0").fetchone()[0]
    print(f"{calls} API calls ({failed} failed), ${cost:.4f}")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--yes", action="store_true", help="really call the API (it costs money)")
    ap.add_argument("--limit", type=int, default=100)
    ap.add_argument("--only", choices=["OK", "ASK", "WRONG", "ANS_WHEN_ASK", "LABEL", "OTHER"])
    ap.add_argument("--match")
    ap.add_argument("--max-usd", type=float, default=5.0)
    ap.add_argument("--model", choices=list(aimod.MODEL_WORDS), default="sonnet",
                    help="the first reader (default sonnet)")
    args = ap.parse_args(argv)

    first = aimod.MODEL_WORDS[args.model]
    second = aimod.second_opinion(first)
    todo = cases(args)
    alone, most = estimate(todo, first)
    checks = sum(p.mode == "check" for _, _, p in todo)
    print(f"{len(todo)} timing messages for the AI ({checks} to double-check, {len(todo) - checks} asks to rescue).")
    print(f"First reader {aimod.display_name(first)}, second opinion {aimod.display_name(second)}.")
    print(f"Estimated cost: about ${alone:.3f} with {aimod.display_name(first)} only, at most ${most:.3f} if "
          f"{aimod.display_name(second)} is asked every time (capped at ${args.max_usd:.2f}).")
    if not args.yes:
        print("Nothing was sent. Run again with --yes to call the API.")
        return 2
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key:
        print("ANTHROPIC_API_KEY is not set.")
        return 1
    try:
        backend = aimod.Backend(key)
    except ImportError:
        print("The anthropic package isn't installed (pip install -r requirements.txt).")
        return 1
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    store = Store(":memory:")
    aimod.set_model(store, args.model)  # the group's default model = the first reader, as in the bot
    ai = aimod.AI(backend, store, monthly_usd=args.max_usd, daily_usd=args.max_usd)
    asyncio.run(evaluate(todo, ai))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
