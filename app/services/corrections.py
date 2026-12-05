"""Undo via action_log. One bot reply may group several actions (e.g. product_create + diary_add)."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta

from app import repo
from app.db import iso
from app.i18n import tr
from app.services import cooking

UNDO_WINDOW = timedelta(hours=24)


class CannotUndo(Exception):
    pass


def last_group(conn: sqlite3.Connection, user_id: int, now: datetime) -> list[sqlite3.Row]:
    """Actions of the user's most recent not-undone change (whole bot reply group)."""
    # product_create is never "the last change" on its own: a product created for a question that was
    # never answered must not be archived by a later «отмени».
    last = conn.execute(
        """SELECT * FROM action_log WHERE user_id = ? AND undone_at IS NULL AND created_at >= ?
               AND NOT (kind = 'product_create' AND bot_message_id IS NULL) ORDER BY id DESC LIMIT 1""",
        (user_id, iso(now - UNDO_WINDOW)),
    ).fetchone()
    if last is None:
        return []
    if last["bot_message_id"] is None:
        return [last]
    return group_for_message(conn, user_id, last["bot_message_id"])


def group_for_message(conn: sqlite3.Connection, user_id: int, bot_message_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM action_log WHERE user_id = ? AND bot_message_id = ? ORDER BY id",
        (user_id, bot_message_id),
    ).fetchall()


def _restore(conn: sqlite3.Connection, table: str, entity_id: int, before: dict, allowed: set[str]) -> None:
    cols = [k for k in before if k in allowed]
    if not cols:
        return
    conn.execute(
        f"UPDATE {table} SET {', '.join(f'{c} = ?' for c in cols)} WHERE id = ?",
        (*[before[c] for c in cols], entity_id),
    )


_DIARY_COLS = {"product_id", "dish_id", "name", "amount", "unit", "kcal", "protein", "fat", "carbs", "approximate"}
_ING_COLS = {"product_id", "name", "amount", "unit", "grams", "kcal", "protein", "fat", "carbs", "approximate"}
_PRODUCT_COLS = {"kcal", "protein", "fat", "carbs", "basis", "source", "source_ref", "trust"}
_USER_COLS = {"goal_kcal", "goal_protein", "goal_fat", "goal_carbs", "day_start_hour", "active_dish_id"}


def undo(conn: sqlite3.Connection, actions: list[sqlite3.Row], now: datetime) -> int:
    """Revert actions in reverse order. Returns how many were undone. Raises CannotUndo."""
    done = 0
    for a in sorted(actions, key=lambda r: r["id"], reverse=True):
        if a["undone_at"]:
            continue
        before = json.loads(a["before_json"]) if a["before_json"] else {}
        kind, eid, uid = a["kind"], a["entity_id"], a["user_id"]
        if kind == "diary_add":
            conn.execute("UPDATE diary_entries SET deleted_at = ? WHERE id = ?", (iso(now), eid))
        elif kind == "diary_delete":
            conn.execute("UPDATE diary_entries SET deleted_at = NULL WHERE id = ?", (eid,))
        elif kind == "diary_update":
            _restore(conn, "diary_entries", eid, before, _DIARY_COLS)
            if before.get("dish_id"):  # dish may have been recalculated since: refresh snapshot
                cooking.recalc(conn, before["dish_id"])
        elif kind in ("ingredient_add", "ingredient_delete", "ingredient_update"):
            if kind == "ingredient_add":
                conn.execute("UPDATE dish_ingredients SET deleted_at = ? WHERE id = ?", (iso(now), eid))
            elif kind == "ingredient_delete":
                conn.execute("UPDATE dish_ingredients SET deleted_at = NULL WHERE id = ?", (eid,))
            else:
                _restore(conn, "dish_ingredients", eid, before, _ING_COLS)
            cooking.recalc(conn, cooking.get_ingredient(conn, eid)["dish_id"])
        elif kind == "dish_start":
            conn.execute("UPDATE dishes SET status = 'archived' WHERE id = ?", (eid,))
            conn.execute("UPDATE users SET active_dish_id = NULL WHERE active_dish_id = ?", (eid,))
            repo.update_user(conn, uid, active_dish_id=before.get("active_dish_id"))
        elif kind == "dish_join":
            repo.update_user(conn, uid, active_dish_id=before.get("active_dish_id"))
        elif kind == "dish_finish":
            if conn.execute("SELECT 1 FROM diary_entries WHERE dish_id = ? AND deleted_at IS NULL", (eid,)).fetchone():
                raise CannotUndo(tr("по блюду уже записаны порции"))
            conn.execute(
                """UPDATE dishes SET status='cooking', finished_at=NULL, final_weight_g=NULL, final_weight_kind=NULL,
                       raw_weight_g=NULL, total_kcal=NULL, total_protein=NULL, total_fat=NULL, total_carbs=NULL
                   WHERE id=?""",
                (eid,),
            )
            for pid in before.get("participants", [uid]):
                if cooking.active_for(conn, pid) is None:  # never steal an already started new dish
                    repo.update_user(conn, pid, active_dish_id=eid)
        elif kind == "dish_update":
            _restore(conn, "dishes", eid, before, {"final_weight_g", "final_weight_kind", "name"})
            cooking.recalc(conn, eid)
        elif kind == "dish_archive":
            conn.execute("UPDATE dishes SET status = ? WHERE id = ?", (before.get("status", "done"), eid))
            for pid in before.get("participants", []):
                if cooking.active_for(conn, pid) is None:  # never steal an already started new dish
                    repo.update_user(conn, pid, active_dish_id=eid)
        elif kind == "product_create":
            conn.execute("UPDATE products SET archived = 1 WHERE id = ?", (eid,))
        elif kind == "product_update":
            _restore(conn, "products", eid, before, _PRODUCT_COLS)
        elif kind == "user_update":
            _restore_user(conn, uid, before)
        else:
            raise CannotUndo(f"unknown action kind {kind}")
        conn.execute("UPDATE action_log SET undone_at = ? WHERE id = ?", (iso(now), a["id"]))
        done += 1
    return done


def _restore_user(conn: sqlite3.Connection, user_id: int, before: dict) -> None:
    fields = {k: v for k, v in before.items() if k in _USER_COLS}
    if fields:
        repo.update_user(conn, user_id, **fields)


def target_for_reply(conn: sqlite3.Connection, user_id: int, bot_message_id: int) -> sqlite3.Row | None:
    """The diary entry or ingredient a bot reply was about (for corrections by reply)."""
    return conn.execute(
        """SELECT * FROM action_log WHERE user_id = ? AND bot_message_id = ?
               AND kind IN ('diary_add', 'ingredient_add') ORDER BY id DESC LIMIT 1""",
        (user_id, bot_message_id),
    ).fetchone()


def last_target(conn: sqlite3.Connection, user_id: int, now: datetime) -> sqlite3.Row | None:
    """Most recent diary entry or ingredient the user added (not undone) within the undo window."""
    return conn.execute(
        """SELECT * FROM action_log WHERE user_id = ? AND undone_at IS NULL AND created_at >= ?
               AND kind IN ('diary_add', 'ingredient_add') ORDER BY id DESC LIMIT 1""",
        (user_id, iso(now - UNDO_WINDOW)),
    ).fetchone()
