"""Personal diary: entries are nutrient snapshots (PROJECT §5, §7.4)."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta

from app import repo
from app.db import iso
from app.nutrition import InvalidAmount, Nutrients, for_amount, local_date, normalize_unit, sum_nutrients
from app.services import cooking, products
from app.services.products import Portion, portion_for

DUPLICATE_WINDOW = timedelta(minutes=3)


def _insert(
    conn: sqlite3.Connection, user: sqlite3.Row, now: datetime, tz: str, *, name: str,
    amount: float, unit: str, n: Nutrients, approximate: bool,
    product_id: int | None = None, dish_id: int | None = None, day_offset: int = 0,
) -> tuple[int, int]:
    day = local_date(now, user["day_start_hour"], tz) + timedelta(days=day_offset)
    cur = conn.execute(
        """INSERT INTO diary_entries (user_id, eaten_at, local_date, product_id, dish_id, name, amount, unit,
               kcal, protein, fat, carbs, approximate, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (user["telegram_id"], iso(now), day.isoformat(), product_id, dish_id, name, amount, unit,
         n.kcal, n.protein, n.fat, n.carbs, int(approximate), iso(now)),
    )
    eid = cur.lastrowid
    aid = repo.log_action(conn, user["telegram_id"], "diary_add", "diary_entries", eid, None, {"name": name})
    return eid, aid


def is_duplicate(
    conn: sqlite3.Connection, user_id: int, now: datetime, amount: float,
    product_id: int | None = None, dish_id: int | None = None,
) -> bool:
    row = conn.execute(
        """SELECT 1 FROM diary_entries WHERE user_id = ? AND deleted_at IS NULL AND created_at >= ?
               AND abs(amount - ?) < 0.5 AND (product_id IS ? AND dish_id IS ?)""",
        (user_id, iso(now - DUPLICATE_WINDOW), amount, product_id, dish_id),
    ).fetchone()
    return row is not None


def add_product(
    conn: sqlite3.Connection, user: sqlite3.Row, product: sqlite3.Row, amount: float, unit: str,
    now: datetime, tz: str, day_offset: int = 0,
) -> tuple[int, int, Portion, bool]:
    """Returns (entry_id, action_id, portion, looks_like_duplicate)."""
    p = portion_for(product, amount, unit)
    dup = is_duplicate(conn, user["telegram_id"], now, p.amount, product_id=product["id"])
    eid, aid = _insert(
        conn, user, now, tz, name=product["name"], amount=p.amount, unit=p.unit, n=p.nutrients,
        approximate=p.approximate, product_id=product["id"], day_offset=day_offset,
    )
    return eid, aid, p, dup


def add_dish_portion(
    conn: sqlite3.Connection, user: sqlite3.Row, dish: sqlite3.Row, grams: float,
    now: datetime, tz: str, day_offset: int = 0,
) -> tuple[int, int, Nutrients, bool]:
    per100 = cooking.per100_of_dish(dish)
    n = for_amount(per100, grams)
    approximate = dish["final_weight_kind"] == "estimated"
    dup = is_duplicate(conn, user["telegram_id"], now, grams, dish_id=dish["id"])
    eid, aid = _insert(
        conn, user, now, tz, name=dish["name"], amount=grams, unit="g", n=n,
        approximate=approximate, dish_id=dish["id"], day_offset=day_offset,
    )
    return eid, aid, n, dup


def entries_for_day(conn: sqlite3.Connection, user_id: int, day: date) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM diary_entries WHERE user_id = ? AND local_date = ? AND deleted_at IS NULL ORDER BY eaten_at, id",
        (user_id, day.isoformat()),
    ).fetchall()


def totals(rows: list[sqlite3.Row]) -> Nutrients:
    return sum_nutrients(Nutrients(r["kcal"], r["protein"], r["fat"], r["carbs"]) for r in rows)


def today(user: sqlite3.Row, now: datetime, tz: str) -> date:
    return local_date(now, user["day_start_hour"], tz)


def get_entry(conn: sqlite3.Connection, entry_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM diary_entries WHERE id = ?", (entry_id,)).fetchone()


def delete_entry(conn: sqlite3.Connection, entry_id: int, user_id: int, now: datetime) -> int:
    conn.execute(
        "UPDATE diary_entries SET deleted_at = ? WHERE id = ? AND user_id = ?", (iso(now), entry_id, user_id)
    )
    return repo.log_action(conn, user_id, "diary_delete", "diary_entries", entry_id)


_SNAPSHOT_COLS = ("product_id", "dish_id", "name", "amount", "unit", "kcal", "protein", "fat", "carbs", "approximate")


def _update_snapshot(conn: sqlite3.Connection, entry: sqlite3.Row, user_id: int, new: dict) -> int:
    before = {k: entry[k] for k in _SNAPSHOT_COLS}
    after = before | new
    cols = ", ".join(f"{k} = ?" for k in _SNAPSHOT_COLS)
    conn.execute(f"UPDATE diary_entries SET {cols} WHERE id = ?", (*after.values(), entry["id"]))
    return repo.log_action(conn, user_id, "diary_update", "diary_entries", entry["id"], before, after)


def change_amount(
    conn: sqlite3.Connection, entry: sqlite3.Row, amount: float, unit: str, user_id: int
) -> tuple[int, Nutrients]:
    """Recompute this entry only, from current product/dish data (PROJECT §7.4)."""
    if entry["dish_id"]:
        dish = cooking.get(conn, entry["dish_id"])
        grams, norm_unit = normalize_unit(amount, unit)
        if norm_unit != "g":
            raise InvalidAmount("dish portions are weighed in grams")
        n = for_amount(cooking.per100_of_dish(dish), grams)
        new = {"amount": grams, "unit": "g", **_n(n)}
    else:
        p = portion_for(products.get(conn, entry["product_id"]), amount, unit)
        new = {"amount": p.amount, "unit": p.unit, **_n(p.nutrients), "approximate": int(p.approximate)}
    return _update_snapshot(conn, entry, user_id, new), Nutrients(new["kcal"], new["protein"], new["fat"], new["carbs"])


def replace_product(
    conn: sqlite3.Connection, entry: sqlite3.Row, product: sqlite3.Row, user_id: int
) -> tuple[int, Nutrients]:
    """«Это была индейка, а не курица»: same amount, other product."""
    p = portion_for(product, entry["amount"], entry["unit"])
    new = {"product_id": product["id"], "dish_id": None, "name": product["name"], "amount": p.amount,
           "unit": p.unit, **_n(p.nutrients), "approximate": int(p.approximate)}
    return _update_snapshot(conn, entry, user_id, new), p.nutrients


def _n(n: Nutrients) -> dict:
    return {"kcal": n.kcal, "protein": n.protein, "fat": n.fat, "carbs": n.carbs}


def week(conn: sqlite3.Connection, user_id: int, last_day: date) -> dict[date, Nutrients]:
    first = last_day - timedelta(days=6)
    rows = conn.execute(
        """SELECT local_date, SUM(kcal) k, SUM(protein) p, SUM(fat) f, SUM(carbs) c FROM diary_entries
           WHERE user_id = ? AND deleted_at IS NULL AND local_date BETWEEN ? AND ? GROUP BY local_date""",
        (user_id, first.isoformat(), last_day.isoformat()),
    ).fetchall()
    return {date.fromisoformat(r["local_date"]): Nutrients(r["k"], r["p"], r["f"], r["c"]) for r in rows}


def last_entry(conn: sqlite3.Connection, user_id: int, since: datetime) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM diary_entries WHERE user_id = ? AND deleted_at IS NULL AND created_at >= ? ORDER BY id DESC LIMIT 1",
        (user_id, iso(since)),
    ).fetchone()
