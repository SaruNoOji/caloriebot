"""Shared parameterized SQL helpers. Business rules live in app/services."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Any, Iterable

from app.db import iso, utcnow

# ---------- users ----------

_USER_FIELDS = {
    "name", "day_start_hour", "goal_kcal", "goal_protein", "goal_fat", "goal_carbs",
    "active_dish_id", "pending_json",
}


def ensure_user(conn: sqlite3.Connection, telegram_id: int, name: str, day_start_hour: int) -> sqlite3.Row:
    conn.execute(
        "INSERT OR IGNORE INTO users (telegram_id, name, day_start_hour) VALUES (?, ?, ?)",
        (telegram_id, name, day_start_hour),
    )
    return get_user(conn, telegram_id)


def get_user(conn: sqlite3.Connection, telegram_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)).fetchone()


def update_user(conn: sqlite3.Connection, telegram_id: int, **fields: Any) -> None:
    bad = set(fields) - _USER_FIELDS
    if bad:
        raise ValueError(f"unknown user fields: {bad}")
    if not fields:
        return
    cols = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(f"UPDATE users SET {cols} WHERE telegram_id = ?", (*fields.values(), telegram_id))


def get_pending(conn: sqlite3.Connection, telegram_id: int) -> dict | None:
    row = conn.execute("SELECT pending_json FROM users WHERE telegram_id = ?", (telegram_id,)).fetchone()
    return json.loads(row["pending_json"]) if row and row["pending_json"] else None


def set_pending(conn: sqlite3.Connection, telegram_id: int, pending: dict | None) -> None:
    value = json.dumps(pending, ensure_ascii=False) if pending else None
    conn.execute("UPDATE users SET pending_json = ? WHERE telegram_id = ?", (value, telegram_id))


# ---------- meta ----------

def meta_get(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def meta_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


# ---------- action log ----------

def log_action(
    conn: sqlite3.Connection,
    user_id: int,
    kind: str,
    entity: str,
    entity_id: int | None,
    before: dict | None = None,
    after: dict | None = None,
) -> int:
    cur = conn.execute(
        "INSERT INTO action_log (user_id, kind, entity, entity_id, before_json, after_json, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            user_id, kind, entity, entity_id,
            json.dumps(before, ensure_ascii=False) if before is not None else None,
            json.dumps(after, ensure_ascii=False) if after is not None else None,
            iso(utcnow()),
        ),
    )
    return cur.lastrowid


def attach_bot_message(conn: sqlite3.Connection, action_ids: Iterable[int], bot_message_id: int) -> None:
    conn.executemany(
        "UPDATE action_log SET bot_message_id = ? WHERE id = ?",
        [(bot_message_id, a) for a in action_ids],
    )


def row_dict(row: sqlite3.Row | None) -> dict | None:
    return dict(row) if row is not None else None


# ---------- AI usage ----------

def record_ai_usage(
    conn: sqlite3.Connection, user_id: int | None, model: str, purpose: str,
    input_tokens: int, output_tokens: int, cost_usd: float, ok: bool,
) -> None:
    conn.execute(
        "INSERT INTO ai_usage (created_at, user_id, model, purpose, input_tokens, output_tokens, cost_usd, ok)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (iso(utcnow()), user_id, model, purpose, input_tokens, output_tokens, cost_usd, int(ok)),
    )


def ai_cost_since(conn: sqlite3.Connection, since: datetime) -> float:
    row = conn.execute("SELECT COALESCE(SUM(cost_usd), 0) AS c FROM ai_usage WHERE created_at >= ?", (iso(since),)).fetchone()
    return float(row["c"])


def ai_calls_since(conn: sqlite3.Connection, user_id: int, since: datetime) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM ai_usage WHERE user_id = ? AND created_at >= ?", (user_id, iso(since))
    ).fetchone()
    return int(row["n"])


# ---------- inbox ----------

def insert_inbox(
    conn: sqlite3.Connection, *, chat_id: int, message_id: int, user_id: int,
    media_group_id: str | None, text: str | None, photo_file_ids: list[str],
    reply_to_message_id: int | None, voice_file_id: str | None = None, voice_seconds: int | None = None,
) -> bool:
    """Returns False if this Telegram message was already stored (duplicate update)."""
    cur = conn.execute(
        "INSERT OR IGNORE INTO inbox (chat_id, message_id, user_id, media_group_id, text, photo_file_ids,"
        " reply_to_message_id, received_at, voice_file_id, voice_seconds) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (chat_id, message_id, user_id, media_group_id, text,
         json.dumps(photo_file_ids) if photo_file_ids else None, reply_to_message_id, iso(utcnow()),
         voice_file_id, voice_seconds),
    )
    return cur.rowcount == 1


def pending_inbox(conn: sqlite3.Connection, user_id: int | None = None) -> list[sqlite3.Row]:
    if user_id is None:
        return conn.execute("SELECT * FROM inbox WHERE status = 'pending' ORDER BY id").fetchall()
    return conn.execute(
        "SELECT * FROM inbox WHERE status = 'pending' AND user_id = ? ORDER BY id", (user_id,)
    ).fetchall()


def mark_inbox(conn: sqlite3.Connection, ids: Iterable[int], status: str, error: str | None = None) -> None:
    conn.executemany(
        "UPDATE inbox SET status = ?, error = ? WHERE id = ?", [(status, error, i) for i in ids]
    )
