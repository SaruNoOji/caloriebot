"""Shared dishes (one cooking batch each): start, join, ingredients, finish, recalc."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

from rapidfuzz import fuzz

from app import repo
from app.db import iso, parse_iso
from app.i18n import tr
from app.nutrition import (
    InvalidAmount, Nutrients, dish_per100, for_amount, raw_weight, remaining_weight, sum_nutrients,
)
from app.services.products import Portion, portion_for
from app.textnorm import norm

DUPLICATE_WINDOW = timedelta(minutes=3)
PORTION_LOOKBACK = timedelta(days=7)
FORGOTTEN_INGREDIENT_WINDOW = timedelta(hours=6)


class NeedsFinalWeight(Exception):
    """Final weight unknown and raw weight cannot be estimated (some mass unknown)."""


def get(conn: sqlite3.Connection, dish_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM dishes WHERE id = ?", (dish_id,)).fetchone()


def active_for(conn: sqlite3.Connection, user_id: int) -> sqlite3.Row | None:
    return conn.execute(
        """SELECT d.* FROM users u JOIN dishes d ON d.id = u.active_dish_id
           WHERE u.telegram_id = ? AND d.status = 'cooking'""",
        (user_id,),
    ).fetchone()


def cooking_dishes(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM dishes WHERE status = 'cooking' ORDER BY id DESC").fetchall()


def start(conn: sqlite3.Connection, user_id: int, name: str, now: datetime) -> tuple[int, int]:
    cur = conn.execute(
        "INSERT INTO dishes (name, status, started_by, started_at) VALUES (?, 'cooking', ?, ?)",
        (name.strip() or tr("Блюдо"), user_id, iso(now)),
    )
    did = cur.lastrowid
    before = repo.get_user(conn, user_id)["active_dish_id"]
    repo.update_user(conn, user_id, active_dish_id=did)
    aid = repo.log_action(conn, user_id, "dish_start", "dishes", did, {"active_dish_id": before}, {"name": name})
    return did, aid


def join(conn: sqlite3.Connection, user_id: int, dish_id: int) -> int:
    before = repo.get_user(conn, user_id)["active_dish_id"]
    repo.update_user(conn, user_id, active_dish_id=dish_id)
    return repo.log_action(conn, user_id, "dish_join", "users", user_id, {"active_dish_id": before}, {"active_dish_id": dish_id})


def ingredients(conn: sqlite3.Connection, dish_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM dish_ingredients WHERE dish_id = ? AND deleted_at IS NULL ORDER BY id", (dish_id,)
    ).fetchall()


def add_ingredient(
    conn: sqlite3.Connection, dish_id: int, product: sqlite3.Row, amount: float, unit: str,
    user_id: int, now: datetime, loss: bool = False,
) -> tuple[int, int, Portion, bool]:
    """Returns (ingredient_id, action_id, portion, looks_like_duplicate). loss=True stores a negative row."""
    p = portion_for(product, amount, unit)
    sign = -1 if loss else 1
    dup = conn.execute(
        """SELECT 1 FROM dish_ingredients WHERE dish_id = ? AND product_id = ? AND deleted_at IS NULL
               AND abs(amount - ?) < 0.5 AND created_at >= ?""",
        (dish_id, product["id"], sign * p.amount, iso(now - DUPLICATE_WINDOW)),
    ).fetchone() is not None
    n = p.nutrients.scale(sign)
    cur = conn.execute(
        """INSERT INTO dish_ingredients (dish_id, product_id, name, amount, unit, grams, kcal, protein, fat, carbs,
               approximate, added_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (dish_id, product["id"], product["name"], sign * p.amount, p.unit,
         None if p.grams is None else sign * p.grams, n.kcal, n.protein, n.fat, n.carbs,
         int(p.approximate), user_id, iso(now)),
    )
    iid = cur.lastrowid
    aid = repo.log_action(conn, user_id, "ingredient_add", "dish_ingredients", iid, None, {"dish_id": dish_id})
    return iid, aid, p, dup


def totals(conn: sqlite3.Connection, dish_id: int) -> tuple[Nutrients, float | None]:
    rows = ingredients(conn, dish_id)
    n = sum_nutrients(Nutrients(r["kcal"], r["protein"], r["fat"], r["carbs"]) for r in rows)
    return n, raw_weight(r["grams"] for r in rows)


def per100_of_dish(dish: sqlite3.Row) -> Nutrients:
    if dish["status"] == "cooking" or dish["final_weight_g"] is None:
        raise InvalidAmount("dish is not finished")
    t = Nutrients(dish["total_kcal"], dish["total_protein"], dish["total_fat"], dish["total_carbs"])
    return dish_per100(t, dish["final_weight_g"])


def finish(
    conn: sqlite3.Connection, dish_id: int, user_id: int, final_weight_g: float | None, now: datetime
) -> int:
    """Finish cooking. final_weight_g None -> estimate = raw weight (marked estimated)."""
    t, raw = totals(conn, dish_id)
    if final_weight_g is None:
        if not raw or raw <= 0:
            raise NeedsFinalWeight()
        final_weight_g, kind = raw, "estimated"
    else:
        kind = "measured"
    if final_weight_g <= 0:
        raise InvalidAmount("final weight must be positive")
    conn.execute(
        """UPDATE dishes SET status='done', finished_at=?, final_weight_g=?, final_weight_kind=?, raw_weight_g=?,
               total_kcal=?, total_protein=?, total_fat=?, total_carbs=? WHERE id=?""",
        (iso(now), final_weight_g, kind, raw, t.kcal, t.protein, t.fat, t.carbs, dish_id),
    )
    participants = [r["telegram_id"] for r in conn.execute(
        "SELECT telegram_id FROM users WHERE active_dish_id = ?", (dish_id,))]
    conn.execute("UPDATE users SET active_dish_id = NULL WHERE active_dish_id = ?", (dish_id,))
    return repo.log_action(conn, user_id, "dish_finish", "dishes", dish_id, {"participants": participants}, None)


def recalc(conn: sqlite3.Connection, dish_id: int) -> int:
    """Recompute a finished dish and all its portions (explicit correction, PROJECT §7.4).

    Returns the number of diary portions updated.
    """
    dish = get(conn, dish_id)
    if dish["status"] == "cooking" or dish["final_weight_g"] is None:  # never finished: nothing to recompute
        return 0
    t, raw = totals(conn, dish_id)
    final = dish["final_weight_g"]
    if dish["final_weight_kind"] == "estimated" and raw and raw > 0:
        final = raw
    conn.execute(
        """UPDATE dishes SET final_weight_g=?, raw_weight_g=?, total_kcal=?, total_protein=?, total_fat=?,
               total_carbs=? WHERE id=?""",
        (final, raw, t.kcal, t.protein, t.fat, t.carbs, dish_id),
    )
    dish = get(conn, dish_id)
    per100 = per100_of_dish(dish)
    approximate = int(dish["final_weight_kind"] == "estimated")
    portions = conn.execute(
        "SELECT id, amount FROM diary_entries WHERE dish_id = ? AND deleted_at IS NULL", (dish_id,)
    ).fetchall()
    for row in portions:
        n = for_amount(per100, row["amount"])
        conn.execute(
            "UPDATE diary_entries SET kcal=?, protein=?, fat=?, carbs=?, approximate=? WHERE id=?",
            (n.kcal, n.protein, n.fat, n.carbs, approximate, row["id"]),
        )
    return len(portions)


def set_final_weight(conn: sqlite3.Connection, dish_id: int, grams: float, user_id: int) -> tuple[int, int]:
    dish = get(conn, dish_id)
    before = {"final_weight_g": dish["final_weight_g"], "final_weight_kind": dish["final_weight_kind"]}
    conn.execute(
        "UPDATE dishes SET final_weight_g = ?, final_weight_kind = 'measured' WHERE id = ?", (grams, dish_id)
    )
    n = recalc(conn, dish_id)
    aid = repo.log_action(conn, user_id, "dish_update", "dishes", dish_id, before,
                          {"final_weight_g": grams, "final_weight_kind": "measured"})
    return aid, n


def get_ingredient(conn: sqlite3.Connection, ingredient_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM dish_ingredients WHERE id = ?", (ingredient_id,)).fetchone()


def delete_ingredient(conn: sqlite3.Connection, ingredient_id: int, user_id: int, now: datetime) -> tuple[int, int]:
    ing = get_ingredient(conn, ingredient_id)
    conn.execute("UPDATE dish_ingredients SET deleted_at = ? WHERE id = ?", (iso(now), ingredient_id))
    aid = repo.log_action(conn, user_id, "ingredient_delete", "dish_ingredients", ingredient_id)
    return aid, recalc(conn, ing["dish_id"])


_ING_COLS = ("product_id", "name", "amount", "unit", "grams", "kcal", "protein", "fat", "carbs", "approximate")


def update_ingredient(
    conn: sqlite3.Connection, ingredient_id: int, product: sqlite3.Row, amount: float, unit: str, user_id: int
) -> tuple[int, int, Portion]:
    """Change amount and/or product of an ingredient; recalculates a finished dish."""
    ing = get_ingredient(conn, ingredient_id)
    p = portion_for(product, amount, unit)
    sign = -1 if ing["amount"] < 0 else 1
    n = p.nutrients.scale(sign)
    before = {k: ing[k] for k in _ING_COLS}
    after = {"product_id": product["id"], "name": product["name"], "amount": sign * p.amount, "unit": p.unit,
             "grams": None if p.grams is None else sign * p.grams, "kcal": n.kcal, "protein": n.protein,
             "fat": n.fat, "carbs": n.carbs, "approximate": int(p.approximate)}
    cols = ", ".join(f"{k} = ?" for k in _ING_COLS)
    conn.execute(f"UPDATE dish_ingredients SET {cols} WHERE id = ?", (*after.values(), ingredient_id))
    aid = repo.log_action(conn, user_id, "ingredient_update", "dish_ingredients", ingredient_id, before, after)
    return aid, recalc(conn, ing["dish_id"]), p


def remaining(conn: sqlite3.Connection, dish: sqlite3.Row) -> float | None:
    if dish["final_weight_g"] is None:
        return None
    portions = [r["amount"] for r in conn.execute(
        "SELECT amount FROM diary_entries WHERE dish_id = ? AND deleted_at IS NULL", (dish["id"],))]
    return remaining_weight(dish["final_weight_g"], portions)


def portion_candidates(conn: sqlite3.Connection, query: str | None, now: datetime) -> list[sqlite3.Row]:
    """Finished dishes with leftovers from the last 7 days, best name match first."""
    rows = conn.execute(
        "SELECT * FROM dishes WHERE status = 'done' AND finished_at >= ? ORDER BY finished_at DESC",
        (iso(now - PORTION_LOOKBACK),),
    ).fetchall()
    rows = [r for r in rows if (remaining(conn, r) or 0) > 0]
    q = norm(query)
    if not q:
        return rows
    scored = [(fuzz.partial_token_sort_ratio(q, norm(r["name"])), r) for r in rows]
    best = max((s for s, _ in scored), default=0)
    return [r for s, r in sorted(scored, key=lambda x: -x[0]) if s >= 70 and s >= best - 10]


def recent_finished_by(conn: sqlite3.Connection, user_id: int, now: datetime) -> sqlite3.Row | None:
    """Last dish this user cooked (started or added to), finished within 6 hours — for forgotten ingredients."""
    row = conn.execute(
        """SELECT d.* FROM dishes d WHERE d.status = 'done' AND d.finished_at >= ?
               AND (d.started_by = ? OR EXISTS (SELECT 1 FROM dish_ingredients i WHERE i.dish_id = d.id AND i.added_by = ?))
           ORDER BY d.finished_at DESC LIMIT 1""",
        (iso(now - FORGOTTEN_INGREDIENT_WINDOW), user_id, user_id),
    ).fetchone()
    return row


def archive(conn: sqlite3.Connection, dish_id: int, user_id: int) -> int:
    """Hide a dish (leftovers gone / deleted). Diary portions keep their snapshots (PROJECT §3.3a)."""
    dish = get(conn, dish_id)
    participants = [r["telegram_id"] for r in conn.execute(
        "SELECT telegram_id FROM users WHERE active_dish_id = ?", (dish_id,))]
    conn.execute("UPDATE dishes SET status = 'archived' WHERE id = ?", (dish_id,))
    conn.execute("UPDATE users SET active_dish_id = NULL WHERE active_dish_id = ?", (dish_id,))
    return repo.log_action(conn, user_id, "dish_archive", "dishes", dish_id,
                           {"status": dish["status"], "participants": participants}, None)


def rename(conn: sqlite3.Connection, dish_id: int, name: str, user_id: int) -> int:
    dish = get(conn, dish_id)
    conn.execute("UPDATE dishes SET name = ? WHERE id = ?", (name, dish_id))
    return repo.log_action(conn, user_id, "dish_update", "dishes", dish_id, {"name": dish["name"]}, {"name": name})


def recent_dishes(conn: sqlite3.Connection, limit: int = 10) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM dishes WHERE status != 'archived' ORDER BY COALESCE(finished_at, started_at) DESC LIMIT ?",
        (limit,),
    ).fetchall()


def age_hours(dish: sqlite3.Row, now: datetime) -> float:
    return (now - parse_iso(dish["started_at"])).total_seconds() / 3600
