"""What auto-deploy did last, for `billy status` and the update messages. No Discord here.

A root timer on the server (deploy/autodeploy.sh) checks GitHub for new commits on main, installs
them at a quiet moment and writes what happened to a small JSON state file. Billy only reads it:
`billy status` shows the state, and each new deploy is announced in the channel chosen with
`billy updates here`.
"""

from __future__ import annotations

import json
import os
import re

from billy.reminders import _span

DEFAULT_STATE = "/opt/billy/autodeploy/state.json"
STALE = 600  # seconds: auto-deploy checks every few minutes, so a state older than this means its timer stopped
MAX_AGE = 86_400  # seconds: a deploy older than this is not announced any more (no surprises after a long downtime)

# keys in the store's meta table
UPDATES_CHANNEL = "updates_channel"  # where update messages go ('billy updates here')
ANNOUNCED = "deploy_announced"  # the id of the last deploy announced (or skipped)


class StateError(Exception):
    """The state file is there but can't be read."""


def state_path() -> str:
    return os.environ.get("BILLY_AUTODEPLOY_STATE", DEFAULT_STATE)


def read_state(path: str) -> dict | None:
    """The state file as a dict, or None when there is none (auto-deploy isn't set up)."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:  # ValueError: bad JSON or bad UTF-8
        raise StateError(str(e)) from e
    if not isinstance(data, dict):
        raise StateError("not a JSON object")
    return data


def _sha(x: object) -> str:
    """A short commit id, safe inside backticks."""
    return re.sub(r"[^0-9A-Za-z]", "", str(x))[:12] if x else ""


def _line(x: object, limit: int = 200) -> str:
    """One line of text from the file (a commit subject or a detail), shortened."""
    text = " ".join(str(x).split()) if x else ""
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _block(x: object, limit: int = 900) -> str:
    """The end of a longer text (test output) for a code block, which it can't break out of."""
    text = str(x).strip().replace("```", "'''") if x else ""
    return text if len(text) <= limit else "…" + text[-(limit - 1):]


def _number(x: object) -> float | None:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def last_deploy(state: dict) -> dict | None:
    ld = state.get("last_deploy")
    return ld if isinstance(ld, dict) and ld.get("id") else None


def announcement(ld: dict) -> str | None:
    """The update message for one deploy, or None when there is nothing to say (a failed rollback
    means Billy is down, so the server's webhook tells people instead)."""
    result = ld.get("result")
    rev = f"`{_sha(ld.get('rev')) or '?'}`"
    before = f"`{_sha(ld.get('from'))}`" if _sha(ld.get("from")) else "the version before"
    if result == "deployed":
        subject = _line(ld.get("subject"))
        text = f"🚀 I've been updated to {rev}" + (f": {subject}" if subject else ".")
        listed = ld.get("commits")
        commits = [c for c in listed if isinstance(c, dict)][:10] if isinstance(listed, list) else []
        if len(commits) > 1:
            text += "\n" + "\n".join(f"• `{_sha(c.get('sha')) or '?'}` {_line(c.get('subject'))}" for c in commits)
        return text
    if result == "tests_failed":
        text = f"⚠️ Update to {rev} skipped: its tests failed. I'm still on {before}."
    elif result == "no_import":
        text = f"⚠️ Update to {rev} skipped: the new code doesn't load. I'm still on {before}."
    elif result == "rolled_back":
        text = f"⚠️ Update to {rev} didn't start, so I went back to {before}."
    else:
        return None
    detail = _block(ld.get("detail"))
    return text + (f"\n```\n{detail}\n```" if detail else "")


def status_line(path: str, now: float) -> str:
    """Auto-deploy's line in `billy status`. Never raises: a broken file gets a short warning."""
    try:
        state = read_state(path)
    except StateError:
        return "🚀 Auto-deploy: ⚠️ I can't read its state file."
    if state is None:
        return "🚀 Auto-deploy: not set up"
    try:
        return _status(state, now)
    except Exception:  # noqa: BLE001 - status must always work
        return "🚀 Auto-deploy: ⚠️ its state file looks wrong."


def _status(state: dict, now: float) -> str:
    st = state.get("state")
    running, main = _sha(state.get("running")), _sha(state.get("main"))
    detail = _line(state.get("detail"), 160)
    why = f" ({detail})" if detail else ""
    ld = last_deploy(state) or {}
    if st == "up_to_date":
        sha = main or running
        text = "on, up to date with main" + (f" (`{sha}`)" if sha else "")
    elif st == "waiting":
        text = f"waiting for a quiet moment to install `{main or '?'}`{why}"
    elif st == "deploying":
        text = f"installing `{main or '?'}` right now"
    elif st == "failed":
        bad = _sha(ld.get("rev")) or main or "?"
        text = (f"⚠️ `{bad}` failed{why}; still on `{running or '?'}`. The next merge will be tried.")
    elif st == "needs_key":
        text = ("⚠️ needs its GitHub key. Add this as a read-only deploy key (GitHub → repo Settings → Deploy keys → "
                "Add deploy key, leave 'Allow write access' off):")
    elif st == "unreachable":
        text = f"⚠️ can't reach GitHub{why}"
    elif st == "paused":
        text = f"paused{why}"
    elif st == "error":
        text = f"⚠️ something went wrong{why}"
    else:
        text = f"⚠️ unknown state `{_sha(st) or '?'}`"
    lines = ["🚀 Auto-deploy: " + text]
    key = _line(state.get("pubkey"), 600)
    if st == "needs_key" and key:
        lines.append(f"```\n{key.replace('`', '')}\n```")
    checked = _number(state.get("checked_ts"))
    if checked is not None and now - checked > STALE:
        lines.append(f"⚠️ Auto-deploy hasn't checked for {_span(now - checked)} (its timer may be stopped).")
    return "\n".join(lines)
