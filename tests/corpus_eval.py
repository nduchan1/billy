"""Score Billy against the hunt corpus (tests/corpus/hunt_cases.jsonl).

~2,000 messages from four adversarial hunts, each with an answer computed independently of Billy's code
(a send/landing time, a send-list, "should ask", a reminder time or a route). Each case also stores
`baseline`: Billy's result when the corpus was last updated. tests/test_corpus.py fails when a case gets
worse. After a deliberate improvement, refresh the baselines:

    python3 tests/corpus_eval.py --update      (prints what changed)
    python3 tests/corpus_eval.py               (just the summary)

This is also the yardstick for comparing AI understanding with the rule parser.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from billy.router import Ctx, route  # noqa: E402
from billy.store import Store  # noqa: E402

CORPUS = Path(__file__).resolve().parent / "corpus" / "hunt_cases.jsonl"
NOW = datetime(2026, 12, 2, 10, 0, 0, tzinfo=timezone.utc).timestamp()  # the time the hunts' reminder answers assume
TRIGGER = re.compile(r"^\s*billy\b[\s,:!]*(.*)$", re.IGNORECASE | re.DOTALL)
HEADS = {
    "Troops needs to be sent at exactly:": "SEND",
    "Start building at exactly:": "BUILD",
    "🛬 Troops land at exactly:": "LAND",
    "🛬 Building finishes at exactly:": "BFIN",
}
# how good a result is: a case may move up this list, never down
RANK = {"WRONG": 0, "LABEL": 1, "OTHER": 1, "ANS_WHEN_ASK": 2, "ASK": 3, "OK": 4, "SKIP": 4}


def _day(note: str | None) -> int:
    note = (note or "").strip(" ()")
    if not note:
        return 0
    if "day before" in note:
        return -1
    if "next day" in note:
        return 1
    m = re.search(r"([+-]?\d+) days", note)
    return int(m.group(1)) if m else 99


def ctx() -> Ctx:
    return Ctx(now=NOW, author_id=1, author_name="X", guild_id=1, channel_id=1, message_id=1, store=Store(":memory:"))


def run(msg: str) -> dict:
    m = TRIGGER.match(msg)
    text = m.group(1) if m else msg
    return parse(route(text, ctx()))


def parse(r) -> dict:
    """A reply (router.Reply) as what evaluate() compares: kind, route, the time(s) shown."""
    out: dict = {"kind": r.kind, "route": r.route, "reply": r.text}
    if r.route == "timing" and r.kind == "answer":
        lines = r.text.splitlines()
        if lines[0] in HEADS:
            t = re.search(r"# \*\*(\d\d:\d\d:\d\d)((?: \([^)]*\))*)\*\*", r.text)
            out.update(head=HEADS[lines[0]], time=[t.group(1), _day(t.group(2))])
        elif "list**" in lines[0]:
            rows: dict = {}
            for ln in lines[1:]:
                mm = re.match(r"• (?:lands |finishes )?\*\*(\d\d:\d\d:\d\d)((?: \([^)]*\))*)\*\* (.*) \((?:travel|build time) [\d:]+\)$", ln)
                if mm:
                    lab = mm.group(3)
                    while lab in rows:
                        lab += "'"
                    rows[lab] = [mm.group(1), _day(mm.group(2))]
            out.update(head="LLIST" if lines[0].startswith("🛬") else "SLIST", rows=rows)
    if r.route == "reminder" and r.kind == "answer":
        due = re.search(r"<t:(\d+):R>", r.text)
        clk = re.search(r"at \*\*(\d\d:\d\d:\d\d)\*\* server time", r.text)
        out.update(due=int(due.group(1)) - NOW if due else None, clock=clk.group(1) if clk else None)
    return out


def evaluate(exp: dict, p: dict) -> str:
    t = exp["t"]
    if t == "any":
        return "SKIP"
    if t == "askok":
        return "OK" if p["kind"] == "asks" else evaluate(exp["sub"], p)
    if t == "ask":
        if p["kind"] == "asks":
            return "OK"
        return "ANS_WHEN_ASK" if p["kind"] == "answer" and p["route"] in ("timing", "reminder") else "OTHER"
    if t in ("rem", "rem_rel"):
        if p["route"] == "reminder" and p["kind"] == "answer":
            if t == "rem":
                return "OK" if p.get("clock") == exp["time"] else "WRONG"
            return "OK" if p.get("due") is not None and abs(p["due"] - exp["secs"]) <= 1 else "WRONG"
        return "ASK" if p["kind"] == "asks" else "OTHER"
    if t == "route":
        want = {"clock/list/cancel": {"clock", "list", "cancel"}, "reminder": {"reminder", "plan_reminder"}}.get(
            exp["route"], {exp["route"]}
        )
        return "OK" if p["route"] in want else "OTHER"
    if p["kind"] == "asks":
        return "ASK"
    if p["route"] != "timing" or "head" not in p:
        return "OTHER"
    if p["head"] not in exp["heads"]:
        return "WRONG"
    if t == "single":
        if "time" not in p or p["time"][0] != exp["time"] or (exp["day"] is not None and p["time"][1] != exp["day"]):
            return "WRONG"
        return "OK"
    if t == "list":
        if "rows" not in p:
            return "WRONG"
        got = sorted((v[0], v[1]) for v in p["rows"].values())
        want = sorted((v[0], v[1]) for v in exp["times"])
        if [g[0] for g in got] != [w[0] for w in want]:
            return "WRONG"
        if any(w[1] is not None and w[1] != g[1] for g, w in zip(got, want)):
            return "WRONG"
        for lab, w in (exp.get("rows") or {}).items():
            if lab not in p["rows"] or p["rows"][lab][0] != w[0]:
                return "LABEL"
        return "OK"
    raise ValueError(exp)


def load() -> list[dict]:
    return [json.loads(line) for line in CORPUS.read_text(encoding="utf-8").splitlines() if line.strip()]


def score(cases: list[dict]) -> list[tuple[dict, str]]:
    return [(c, evaluate(c["exp"], run(c["msg"]))) for c in cases]


def main(argv: list[str]) -> None:
    cases = load()
    results = score(cases)
    print("now:", dict(Counter(s for _, s in results)))
    print("baseline:", dict(Counter(c.get("baseline") for c in cases)))
    changed = [(c, s) for c, s in results if c.get("baseline") != s]
    for c, s in changed:
        print(f"  {c.get('baseline')} -> {s}: {c['msg'][:100]!r}")
    if "--update" in argv:
        with CORPUS.open("w", encoding="utf-8") as f:
            for c, s in results:
                c["baseline"] = s
                f.write(json.dumps(c, ensure_ascii=False) + "\n")
        print(f"updated {len(changed)} baselines")


if __name__ == "__main__":
    main(sys.argv[1:])
