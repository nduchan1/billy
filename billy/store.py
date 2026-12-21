"""SQLite storage: reminders, send plans (the answers you can react ⏰ to), a few settings, and the AI's costs.

The schema is versioned with PRAGMA user_version; MIGRATIONS[i] takes a database from
version i to i + 1. Never edit an old migration: add a new one.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_DB = os.environ.get("BILLY_DB", str(Path(__file__).resolve().parent.parent / "data" / "billy.db"))

# reminder states
PENDING, DELIVERED, CANCELLED, FAILED = 0, 1, 2, 3

MIGRATIONS = [
    # 0 -> 1: the original schema (as created before migrations existed; IF NOT EXISTS keeps old DBs intact)
    """
    CREATE TABLE IF NOT EXISTS reminders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id INTEGER NOT NULL,
        channel_id INTEGER NOT NULL,
        author_id INTEGER NOT NULL,
        targets TEXT NOT NULL,          -- space-separated user ids to ping
        due_ts REAL NOT NULL,           -- unix time (UTC)
        text TEXT NOT NULL,
        created_ts REAL NOT NULL,
        done INTEGER NOT NULL DEFAULT 0 -- 0 pending, 1 delivered, 2 cancelled, 3 failed
    );
    CREATE INDEX IF NOT EXISTS reminders_due ON reminders(done, due_ts);
    """,
    # 1 -> 2: delivery tracking, send-time anchors, send plans; the unused offset table goes
    """
    ALTER TABLE reminders ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE reminders ADD COLUMN next_try_ts REAL;
    ALTER TABLE reminders ADD COLUMN last_error TEXT;
    ALTER TABLE reminders ADD COLUMN delivered_ts REAL;
    ALTER TABLE reminders ADD COLUMN message_id INTEGER;
    ALTER TABLE reminders ADD COLUMN anchor_ts REAL;      -- the send/start moment a reminder leads up to
    ALTER TABLE reminders ADD COLUMN detail TEXT;         -- e.g. "lands 19:04:59 • travel 3:06:08"
    ALTER TABLE reminders ADD COLUMN plan_id INTEGER;     -- set when made from a ⏰ on a send plan
    ALTER TABLE reminders ADD COLUMN source_message_id INTEGER;  -- the message that created it
    CREATE TABLE IF NOT EXISTS plans (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id INTEGER NOT NULL,
        channel_id INTEGER NOT NULL,
        message_id INTEGER NOT NULL UNIQUE,  -- Billy's answer message
        author_id INTEGER NOT NULL,
        created_ts REAL NOT NULL,
        rows TEXT NOT NULL                   -- JSON list of PlanRow
    );
    DROP TABLE IF EXISTS guild_settings;
    """,
    # 2 -> 3: who asked for reminders on which send plan (so an edit or a ⏰ removal can't lose anyone's),
    # what Billy answered to each message (so an edit works after a restart), and retry bookkeeping
    """
    ALTER TABLE reminders ADD COLUMN first_fail_ts REAL;   -- first failed delivery attempt
    CREATE TABLE IF NOT EXISTS plan_subs (
        plan_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,           -- who asked (⏰ or a reply)
        who TEXT NOT NULL,                  -- key: the players reminded of unnamed rows, space-separated ids
        mentions TEXT NOT NULL,             -- space-separated ids mentioned in the reply
        include_author INTEGER NOT NULL,
        lead REAL NOT NULL,                 -- seconds before each send
        reminder_ids TEXT NOT NULL,         -- the reminders this subscription made, space-separated
        source_message_id INTEGER,          -- the reply that asked, if any (NULL for ⏰)
        created_ts REAL NOT NULL,
        PRIMARY KEY (plan_id, user_id, who)
    );
    CREATE TABLE IF NOT EXISTS answers (
        message_id INTEGER PRIMARY KEY,     -- the user's "billy ..." message
        channel_id INTEGER NOT NULL,
        reply_ids TEXT NOT NULL,            -- Billy's answer messages, space-separated
        reminder_ids TEXT NOT NULL,         -- reminders the message made, space-separated
        content TEXT NOT NULL,              -- the message as answered
        created_ts REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS reminders_plan ON reminders(plan_id, done);
    """,
    # 3 -> 4: small settings and state as key/value pairs: when Billy was last connected (so a restart can
    # answer what it missed), the channel for update messages, the last deploy announced
    """
    CREATE TABLE IF NOT EXISTS meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """,
    # 4 -> 5: every AI call and what it cost (the monthly/daily budget, `billy ai`, `billy status`)
    """
    CREATE TABLE IF NOT EXISTS ai_usage (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts REAL NOT NULL,                   -- unix time of the call
        model TEXT NOT NULL,                -- the model that answered (or was asked, if none did)
        purpose TEXT NOT NULL,              -- "check" / "rescue" (timing messages) or "chat"
        input_tokens INTEGER NOT NULL DEFAULT 0,
        output_tokens INTEGER NOT NULL DEFAULT 0,
        cache_read_tokens INTEGER NOT NULL DEFAULT 0,
        cache_write_tokens INTEGER NOT NULL DEFAULT 0,
        cost_usd REAL NOT NULL DEFAULT 0,
        ok INTEGER NOT NULL,                -- 1 = a usable answer
        error TEXT,                         -- why not: an error class, "refusal", "invalid JSON", ...
        message_id INTEGER                  -- the user's message it was for
    );
    CREATE INDEX IF NOT EXISTS ai_usage_ts ON ai_usage(ts);
    """,
    # 5 -> 6: who each AI call was for and how long it took (`billy ai`; the timing check's deadline), and the
    # per-player limits (AI chat, questions about the past, searches) kept here, so a restart or an update
    # doesn't reset them
    """
    ALTER TABLE ai_usage ADD COLUMN user_id INTEGER;       -- the player whose message it was for (NULL: not known)
    ALTER TABLE ai_usage ADD COLUMN duration_ms INTEGER;   -- how long the call took, retries included (NULL: not measured)
    CREATE TABLE IF NOT EXISTS user_limits (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        kind TEXT NOT NULL,                 -- what was used: "chat", "history", "search", ...
        ts REAL NOT NULL                    -- when it was allowed (it counts towards the limit from then on)
    );
    CREATE INDEX IF NOT EXISTS user_limits_user ON user_limits(user_id, kind, ts);
    """,
    # 6 -> 7: an answer that may not show what its row says (an update of it failed or was cut off by a stop, or the
    # catch-up took Billy's reply as the answer to a question whose answer went out unrecorded): the next catch-up
    # brings it up to date, however old the question (within the edit window)
    """
    ALTER TABLE answers ADD COLUMN redo INTEGER NOT NULL DEFAULT 0;
    """,
]

_COLS = (
    "id, guild_id, channel_id, author_id, targets, due_ts, text, created_ts, done, attempts, last_error, "
    "anchor_ts, detail, plan_id, source_message_id, first_fail_ts"
)


_ANSWER_COLS = "message_id, channel_id, reply_ids, reminder_ids, content, redo"


def _answered(r) -> Answered:
    return Answered(r[0], r[1], _ids(r[2]), _ids(r[3]), r[4], bool(r[5]))


def _ids(text: str) -> list[int]:
    return [int(x) for x in text.split()]


def _join(ids) -> str:
    return " ".join(map(str, ids))


@dataclass
class Reminder:
    id: int
    guild_id: int
    channel_id: int
    author_id: int
    targets: list[int]
    due_ts: float
    text: str
    created_ts: float
    done: int = PENDING
    attempts: int = 0
    last_error: str | None = None
    anchor_ts: float | None = None
    detail: str | None = None
    plan_id: int | None = None
    source_message_id: int | None = None
    first_fail_ts: float | None = None


@dataclass
class PlanRow:
    """One send in an answer: when to send, and who (if the row names someone)."""

    send_ts: float
    send_clock: str
    label: str = ""
    user_id: int | None = None  # the row's label is a mention: that player gets the reminder
    detail: str = ""  # "lands 19:04:59 • travel 3:06:08"
    verb: str = "send"  # "send" | "start building"


@dataclass
class Plan:
    id: int
    guild_id: int
    channel_id: int
    message_id: int
    author_id: int
    rows: list[PlanRow] = field(default_factory=list)


@dataclass
class PlanSub:
    """Someone asked for reminders on a send plan (with ⏰, or a reply like 'remind @Kvis 5 min before')."""

    plan_id: int
    user_id: int
    who: str
    mentions: list[int]
    include_author: bool
    lead: float
    reminder_ids: list[int]
    source_message_id: int | None = None


@dataclass
class Answered:
    """What Billy sent for one user message (so an edit can update it)."""

    message_id: int
    channel_id: int
    reply_ids: list[int]
    reminder_ids: list[int]
    content: str
    redo: bool = False  # what Discord shows may not match this row yet: the next catch-up brings it up to date


class Store:
    def __init__(self, path: str = DEFAULT_DB) -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA busy_timeout = 3000")
        if path != ":memory:":
            self.db.execute("PRAGMA journal_mode = WAL")
        self._migrate()

    def _migrate(self) -> None:
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0 and self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'reminders'"
        ).fetchone():
            # a database from before migrations: it already has the version-1 schema
            cols = {r[1] for r in self.db.execute("PRAGMA table_info(reminders)")}
            version = 3 if "first_fail_ts" in cols else 2 if "attempts" in cols else 1
        for i in range(version, len(MIGRATIONS)):
            self.db.executescript(f"BEGIN; {MIGRATIONS[i]}; PRAGMA user_version = {i + 1}; COMMIT;")
        if version > len(MIGRATIONS):
            raise RuntimeError(f"database is version {version}, newer than this code ({len(MIGRATIONS)})")
        self.db.execute(f"PRAGMA user_version = {len(MIGRATIONS)}")
        self.db.commit()

    @property
    def version(self) -> int:
        return self.db.execute("PRAGMA user_version").fetchone()[0]

    # --- reminders ---
    def add_reminder(
        self, guild_id: int, channel_id: int, author_id: int, targets: list[int], due_ts: float, text: str,
        *, anchor_ts: float | None = None, detail: str | None = None, plan_id: int | None = None,
        source_message_id: int | None = None,
    ) -> int:
        cur = self.db.execute(
            "INSERT INTO reminders (guild_id, channel_id, author_id, targets, due_ts, text, created_ts, anchor_ts, detail, "
            "plan_id, source_message_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (guild_id, channel_id, author_id, " ".join(map(str, targets)), due_ts, text, time.time(), anchor_ts, detail,
             plan_id, source_message_id),
        )
        self.db.commit()
        return int(cur.lastrowid or 0)

    def _rows(self, sql: str, args: tuple) -> list[Reminder]:
        return [
            Reminder(r[0], r[1], r[2], r[3], _ids(r[4]), r[5], r[6], r[7], r[8], r[9], r[10], r[11], r[12], r[13], r[14],
                     r[15])
            for r in self.db.execute(sql, args).fetchall()
        ]

    def due_reminders(self, now_ts: float) -> list[Reminder]:
        """Pending reminders that are due, and whose retry time (after a failed send) has come."""
        return self._rows(
            f"SELECT {_COLS} FROM reminders WHERE done = 0 AND due_ts <= ? AND (next_try_ts IS NULL OR next_try_ts <= ?) "
            "ORDER BY due_ts, id",
            (now_ts, now_ts),
        )

    def pending(self, guild_id: int) -> list[Reminder]:
        return self._rows(f"SELECT {_COLS} FROM reminders WHERE done = 0 AND guild_id = ? ORDER BY due_ts, id", (guild_id,))

    def get(self, guild_id: int, reminder_id: int) -> Reminder | None:
        rows = self._rows(f"SELECT {_COLS} FROM reminders WHERE id = ? AND guild_id = ?", (reminder_id, guild_id))
        return rows[0] if rows else None

    def mark_done(self, reminder_id: int, delivered_ts: float | None = None, message_id: int | None = None) -> None:
        self.db.execute(
            "UPDATE reminders SET done = 1, delivered_ts = ?, message_id = ? WHERE id = ?",
            (delivered_ts if delivered_ts is not None else time.time(), message_id, reminder_id),
        )
        self.db.commit()

    def mark_retry(self, reminder_id: int, next_try_ts: float, error: str, now_ts: float | None = None) -> None:
        self.db.execute(
            "UPDATE reminders SET attempts = attempts + 1, next_try_ts = ?, last_error = ?, "
            "first_fail_ts = COALESCE(first_fail_ts, ?) WHERE id = ? AND done = 0",
            (next_try_ts, error[:300], now_ts if now_ts is not None else time.time(), reminder_id),
        )
        self.db.commit()

    def mark_failed(self, reminder_id: int, error: str) -> None:
        self.db.execute(
            "UPDATE reminders SET done = 3, attempts = attempts + 1, last_error = ? WHERE id = ? AND done = 0",
            (error[:300], reminder_id),
        )
        self.db.commit()

    def cancel(self, guild_id: int, reminder_id: int) -> Reminder | None:
        """Cancel a pending reminder; returns it (truthy) or None if there was none."""
        r = self.get(guild_id, reminder_id)
        if r is None or r.done != PENDING:
            return None
        self.db.execute("UPDATE reminders SET done = 2 WHERE id = ? AND done = 0", (reminder_id,))
        self.db.commit()
        return r

    def cancel_ids(self, reminder_ids: list[int]) -> int:
        n = 0
        for rid in reminder_ids:
            n += self.db.execute("UPDATE reminders SET done = 2 WHERE id = ? AND done = 0", (rid,)).rowcount
        self.db.commit()
        return n

    def failed_since(self, guild_id: int, since_ts: float) -> list[Reminder]:
        return self._rows(
            f"SELECT {_COLS} FROM reminders WHERE done = 3 AND guild_id = ? AND due_ts >= ? ORDER BY due_ts", (guild_id, since_ts)
        )

    # --- send plans (answers you can react ⏰ to) ---
    def add_plan(self, guild_id: int, channel_id: int, message_id: int, author_id: int, rows: list[PlanRow]) -> int:
        payload = json.dumps([r.__dict__ for r in rows])
        cur = self.db.execute(
            "INSERT INTO plans (guild_id, channel_id, message_id, author_id, created_ts, rows) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(message_id) DO UPDATE SET rows = excluded.rows, created_ts = excluded.created_ts",
            (guild_id, channel_id, message_id, author_id, time.time(), payload),
        )
        self.db.commit()
        row = self.db.execute("SELECT id FROM plans WHERE message_id = ?", (message_id,)).fetchone()
        return int(row[0] if row else cur.lastrowid or 0)

    _PLAN_COLS = "id, guild_id, channel_id, message_id, author_id, rows"

    @staticmethod
    def _plan(r: tuple) -> Plan:
        return Plan(r[0], r[1], r[2], r[3], r[4], [PlanRow(**x) for x in json.loads(r[5])])

    def plan_by_message(self, message_id: int) -> Plan | None:
        r = self.db.execute(f"SELECT {self._PLAN_COLS} FROM plans WHERE message_id = ?", (message_id,)).fetchone()
        return self._plan(r) if r else None

    def plan_reminders(self, plan_id: int, user_id: int | None = None) -> list[Reminder]:
        """Pending reminders made from a plan (for one ⏰ user: the ones they set)."""
        sql = f"SELECT {_COLS} FROM reminders WHERE done = 0 AND plan_id = ?"
        args: tuple = (plan_id,)
        if user_id is not None:
            sql += " AND author_id = ?"
            args = (plan_id, user_id)
        return self._rows(sql + " ORDER BY due_ts, id", args)

    def live_plans(self, now_ts: float) -> list[Plan]:
        """Plans with at least one send still to come (their ⏰ reactions still matter)."""
        plans = map(self._plan, self.db.execute(f"SELECT {self._PLAN_COLS} FROM plans ORDER BY id"))
        return [p for p in plans if any(row.send_ts > now_ts for row in p.rows)]

    def delete_plan(self, message_id: int) -> int:
        """Forget a plan and cancel its pending reminders. Returns how many were cancelled."""
        plan = self.plan_by_message(message_id)
        if plan is None:
            return 0
        n = self.db.execute("UPDATE reminders SET done = 2 WHERE plan_id = ? AND done = 0", (plan.id,)).rowcount
        self.db.execute("DELETE FROM plans WHERE id = ?", (plan.id,))
        self.db.execute("DELETE FROM plan_subs WHERE plan_id = ?", (plan.id,))
        self.db.commit()
        return n

    # --- who asked for reminders on a plan ---
    _SUB_COLS = "plan_id, user_id, who, mentions, include_author, lead, reminder_ids, source_message_id"

    def _subs(self, where: str, args: tuple) -> list[PlanSub]:
        return [
            PlanSub(r[0], r[1], r[2], _ids(r[3]), bool(r[4]), r[5], _ids(r[6]), r[7])
            for r in self.db.execute(f"SELECT {self._SUB_COLS} FROM plan_subs WHERE {where} ORDER BY created_ts", args)
        ]

    def save_sub(self, sub: PlanSub) -> None:
        self.db.execute(
            f"INSERT OR REPLACE INTO plan_subs ({self._SUB_COLS}, created_ts) VALUES (?,?,?,?,?,?,?,?,?)",
            (sub.plan_id, sub.user_id, sub.who, _join(sub.mentions), int(sub.include_author), sub.lead,
             _join(sub.reminder_ids), sub.source_message_id, time.time()),
        )
        self.db.commit()

    def get_sub(self, plan_id: int, user_id: int, who: str) -> PlanSub | None:
        found = self._subs("plan_id = ? AND user_id = ? AND who = ?", (plan_id, user_id, who))
        return found[0] if found else None

    def plan_subs(self, plan_id: int, user_id: int | None = None) -> list[PlanSub]:
        if user_id is None:
            return self._subs("plan_id = ?", (plan_id,))
        return self._subs("plan_id = ? AND user_id = ?", (plan_id, user_id))

    def drop_subs(self, subs: list[PlanSub]) -> int:
        """Forget these subscriptions and cancel their pending reminders. Returns how many were cancelled."""
        n = 0
        for sub in subs:
            n += self.cancel_ids(sub.reminder_ids)
            self.db.execute("DELETE FROM plan_subs WHERE plan_id = ? AND user_id = ? AND who = ?",
                            (sub.plan_id, sub.user_id, sub.who))
        self.db.commit()
        return n

    def subs_from_message(self, source_message_id: int) -> list[PlanSub]:
        return self._subs("source_message_id = ?", (source_message_id,))

    # --- what Billy answered (so an edit can update it, also after a restart) ---
    def save_answer(self, message_id: int, channel_id: int, reply_ids: list[int], reminder_ids: list[int], content: str,
                    redo: bool = False) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO answers (message_id, channel_id, reply_ids, reminder_ids, content, created_ts, redo) "
            "VALUES (?,?,?,?,?,?,?)",
            (message_id, channel_id, _join(reply_ids), _join(reminder_ids), content, time.time(), int(redo)),
        )
        self.db.commit()

    def get_answer(self, message_id: int) -> Answered | None:
        r = self.db.execute(f"SELECT {_ANSWER_COLS} FROM answers WHERE message_id = ?", (message_id,)).fetchone()
        return _answered(r) if r else None

    def open_answers(self, now_ts: float) -> list[Answered]:
        """Answers that still matter: their send plan has a send to come, or a reminder they set is pending (an edit
        of the question made while Billy was away must still reach them), or they are to be brought up to date."""
        live = {p.message_id for p in self.live_plans(now_ts)}
        pending = {r[0] for r in self.db.execute("SELECT id FROM reminders WHERE done = 0")}
        rows = self.db.execute(f"SELECT {_ANSWER_COLS} FROM answers ORDER BY message_id")
        found = [_answered(r) for r in rows]
        return [a for a in found
                if a.redo or (a.reply_ids and a.reply_ids[0] in live) or pending.intersection(a.reminder_ids)]

    # --- settings and state (key/value) ---
    def get_meta(self, key: str, default: str | None = None) -> str | None:
        r = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return r[0] if r else default

    def set_meta(self, key: str, value: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))
        self.db.commit()

    def del_meta(self, key: str) -> bool:
        """Forget a setting. Returns whether there was one."""
        n = self.db.execute("DELETE FROM meta WHERE key = ?", (key,)).rowcount
        self.db.commit()
        return n > 0

    # --- AI calls and their cost ---
    def add_ai_usage(
        self, ts: float, model: str, purpose: str, input_tokens: int, output_tokens: int, cache_read_tokens: int,
        cache_write_tokens: int, cost_usd: float, ok: bool, error: str | None = None, message_id: int | None = None,
        user_id: int | None = None, duration_ms: int | None = None,
    ) -> None:
        self.db.execute(
            "INSERT INTO ai_usage (ts, model, purpose, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, "
            "cost_usd, ok, error, message_id, user_id, duration_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ts, model, purpose, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, cost_usd, int(ok),
             error[:200] if error else None, message_id, user_id, duration_ms),
        )
        self.db.commit()

    def ai_spend(self, since_ts: float) -> tuple[float, int]:
        """(cost in USD, number of calls) since a moment."""
        r = self.db.execute("SELECT COALESCE(SUM(cost_usd), 0), COUNT(*) FROM ai_usage WHERE ts >= ?", (since_ts,)).fetchone()
        return float(r[0]), int(r[1])

    def ai_spend_by_model(self, since_ts: float) -> list[tuple[str, float, int]]:
        """[(model, cost in USD, number of calls)] since a moment, the most expensive first."""
        rows = self.db.execute(
            "SELECT model, COALESCE(SUM(cost_usd), 0), COUNT(*) FROM ai_usage WHERE ts >= ? GROUP BY model "
            "ORDER BY 2 DESC, model", (since_ts,)).fetchall()
        return [(str(m), float(c), int(n)) for m, c, n in rows]

    def ai_last_call(self) -> tuple[float, bool, str | None] | None:
        """(when, whether it worked, the error) of the newest AI call, if any."""
        r = self.db.execute("SELECT ts, ok, error FROM ai_usage ORDER BY ts DESC, id DESC LIMIT 1").fetchone()
        return (float(r[0]), bool(r[1]), r[2]) if r else None

    def ai_durations(self, since_ts: float, purposes: tuple[str, ...]) -> list[int]:
        """How long (ms) the AI calls for these purposes took since a moment: the ones with a usable answer that
        were timed (`billy ai`: how long timing checks take)."""
        if not purposes:
            return []
        marks = ",".join("?" * len(purposes))
        rows = self.db.execute(
            f"SELECT duration_ms FROM ai_usage WHERE ts >= ? AND ok = 1 AND duration_ms IS NOT NULL "
            f"AND purpose IN ({marks}) ORDER BY id", (since_ts, *purposes)).fetchall()
        return [int(r[0]) for r in rows]

    # --- per-player limits (AI chat, questions about the past, searches) ---
    def take_limit(self, user_id: int, kind: str, limit: int, window: float, now_ts: float) -> bool:
        """Has `user_id` used `kind` fewer than `limit` times in the last `window` seconds? Then this use is
        recorded and counts from now on. No await happens between the count and the record, so two uses at once
        can't both slip under the limit."""
        n = self.db.execute("SELECT COUNT(*) FROM user_limits WHERE user_id = ? AND kind = ? AND ts > ?",
                            (user_id, kind, now_ts - window)).fetchone()[0]
        if n >= limit:
            return False
        self.db.execute("INSERT INTO user_limits (user_id, kind, ts) VALUES (?, ?, ?)", (user_id, kind, now_ts))
        self.db.commit()
        return True

    def give_back(self, user_id: int, kind: str, ts: float) -> None:
        """Undo one take_limit() of `kind` made at `ts`: a use that turned out not to count (a search that asks
        for a name before Discord is asked)."""
        self.db.execute("DELETE FROM user_limits WHERE id = (SELECT MAX(id) FROM user_limits WHERE user_id = ? AND "
                        "kind = ? AND ts = ?)", (user_id, kind, ts))
        self.db.commit()

    def prune(self, now_ts: float | None = None) -> None:
        """Forget answers older than 30 days, AI call records older than 90 days, limit records older than a day
        (no limit looks back further), and plans (with their subscriptions) whose sends are all past."""
        now_ts = now_ts if now_ts is not None else time.time()
        self.db.execute("DELETE FROM answers WHERE created_ts < ?", (now_ts - 30 * 86_400,))
        self.db.execute("DELETE FROM ai_usage WHERE ts < ?", (now_ts - 90 * 86_400,))
        self.db.execute("DELETE FROM user_limits WHERE ts < ?", (now_ts - 86_400,))
        old = [r[0] for r in self.db.execute("SELECT id FROM plans WHERE created_ts < ?", (now_ts - 8 * 86_400,))]
        for pid in old:
            if not self.db.execute("SELECT 1 FROM reminders WHERE plan_id = ? AND done = 0", (pid,)).fetchone():
                self.db.execute("DELETE FROM plan_subs WHERE plan_id = ?", (pid,))
                self.db.execute("DELETE FROM plans WHERE id = ?", (pid,))
        self.db.commit()

    # --- status ---
    def counts(self, guild_id: int | None = None) -> dict[str, int]:
        sql = "SELECT done, COUNT(*) FROM reminders"
        args: tuple = ()
        if guild_id is not None:
            sql += " WHERE guild_id = ?"
            args = (guild_id,)
        return {str(k): v for k, v in self.db.execute(sql + " GROUP BY done", args).fetchall()}
