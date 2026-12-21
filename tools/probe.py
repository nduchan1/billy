"""Probe Billy's message handling without Discord (a dev tool for testing phrasings).

Usage:
  python3 tools/probe.py "billy sent at 15:58:51, travel 3:06:08" "billy land 19:04:59 3:06:08"
  python3 tools/probe.py --file msgs.txt          (one message per line)
  python3 tools/probe.py --json ...               (JSON lines instead of text)

Messages may include or omit the leading "billy". It runs the real router (billy/router.py) with an
in-memory database and the current time, exactly what the bot does with a message. A `billy search` shows the
query it would send to Discord's search (there is no Discord here).
"""

import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from billy import search as srch  # noqa: E402
from billy.router import Ctx, prepare, rules_reply  # noqa: E402
from billy.store import Store  # noqa: E402

TRIGGER = re.compile(r"^\s*billy\b[\s,:!]*(.*)$", re.IGNORECASE | re.DOTALL)
_STORE = Store(":memory:")


def run(content: str, now: float | None = None) -> dict:
    m = TRIGGER.match(content)
    text = m.group(1) if m else content
    ctx = Ctx(now=now if now is not None else time.time(), author_id=1, author_name="X", guild_id=1, channel_id=1,
              message_id=1, store=_STORE)
    try:
        prepared = prepare(text, ctx)
        if prepared.mode == "search" and prepared.search is not None:  # no Discord here: what would be searched
            return {"route": "search", "kind": "answer", "reply": "would search: " + srch.describe(prepared.search),
                    "plan": 0}
        r = rules_reply(prepared, ctx)  # = route(): the rules' answer
        return {"route": r.route, "kind": r.kind, "reply": r.text, "plan": len(r.plan)}
    except Exception as e:  # a crash in Billy is a bug
        return {"route": "?", "kind": "CRASH", "reply": f"{type(e).__name__}: {e}", "plan": 0}


def main(argv: list[str]) -> None:
    as_json = "--json" in argv
    argv = [a for a in argv if a != "--json"]
    if argv[:1] == ["--file"]:
        with open(argv[1], encoding="utf-8") as f:
            msgs = [line.rstrip("\n") for line in f if line.strip()]
    else:
        msgs = argv
    for m in msgs:
        r = run(m)
        if as_json:
            print(json.dumps({"message": m, **r}, ensure_ascii=False))
        else:
            print(f"{m!r}\n   [{r['kind']}/{r['route']}] " + r["reply"].replace("\n", " | "))


if __name__ == "__main__":
    main(sys.argv[1:])
