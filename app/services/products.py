"""Shared product base: create, update, local fuzzy search."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from rapidfuzz import fuzz

from app import repo
from app.db import iso, utcnow
from app.nutrition import Nutrients, amount_in_basis, for_amount
from app.textnorm import name_key, norm

MATCH_THRESHOLD = 88
OVERWRITE_THRESHOLD = 97  # a label may replace shared values only on a near-exact match
BRAND_THRESHOLD = 80


@dataclass
class ProductData:
    name: str
    per100: Nutrients
    source: str  # label | off | usda | manual | estimate
    trust: str  # verified | external | approximate
    basis: str = "g"
    brand: str | None = None
    variant: str | None = None
    state: str = "na"
    source_ref: str | None = None
    barcode: str | None = None
    density_g_per_ml: float | None = None
    piece_weight_g: float | None = None
    aliases: list[str] = field(default_factory=list)


def per100_of(row: sqlite3.Row) -> Nutrients:
    return Nutrients(row["kcal"], row["protein"], row["fat"], row["carbs"])


@dataclass(frozen=True)
class Portion:
    amount: float  # in product basis units
    unit: str  # 'g' | 'ml' (product basis)
    grams: float | None
    nutrients: Nutrients
    approximate: bool


def portion_for(row: sqlite3.Row, amount: float, unit: str) -> Portion:
    """Nutrients of `amount unit` of a product. Raises nutrition.NutritionError if not computable."""
    in_basis, approx = amount_in_basis(
        amount, unit, row["basis"], row["density_g_per_ml"], row["piece_weight_g"]
    )
    if row["basis"] == "g":
        grams = in_basis
    else:
        grams = in_basis * row["density_g_per_ml"] if row["density_g_per_ml"] else None
    return Portion(
        amount=in_basis,
        unit=row["basis"],
        grams=grams,
        nutrients=for_amount(per100_of(row), in_basis),
        approximate=approx or row["trust"] == "approximate",
    )


def get(conn: sqlite3.Connection, product_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()


def names_of(conn: sqlite3.Connection, row) -> list[str]:
    """Product name and all its aliases (for matching standard piece weights)."""
    aliases = [r["alias"] for r in conn.execute(
        "SELECT alias FROM product_aliases WHERE product_id = ?", (row["id"],))]
    return [row["name"], *aliases]


def with_piece_weight(row, grams: float) -> dict:
    """Copy of a product row with a (standard) piece weight; the stored product is not changed."""
    return dict(row) | {"piece_weight_g": grams}


def by_barcode(conn: sqlite3.Connection, barcode: str) -> sqlite3.Row | None:
    """Product with this barcode; an archived one (e.g. creation undone) is revived — barcode is UNIQUE."""
    row = conn.execute("SELECT * FROM products WHERE barcode = ?", (barcode,)).fetchone()
    if row is not None and row["archived"]:
        conn.execute("UPDATE products SET archived = 0 WHERE id = ?", (row["id"],))
        row = get(conn, row["id"])
    return row


def add_aliases(conn: sqlite3.Connection, product_id: int, names: list[str | None]) -> None:
    for n in names:
        a = norm(n)
        if a:
            conn.execute(
                "INSERT OR IGNORE INTO product_aliases (alias, product_id) VALUES (?, ?)", (a, product_id)
            )


def create(conn: sqlite3.Connection, data: ProductData, user_id: int) -> int:
    cur = conn.execute(
        """INSERT INTO products (name, brand, variant, state, basis, kcal, protein, fat, carbs,
               density_g_per_ml, piece_weight_g, barcode, source, source_ref, trust, name_key, created_by)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            data.name, data.brand, data.variant, data.state, data.basis,
            data.per100.kcal, data.per100.protein, data.per100.fat, data.per100.carbs,
            data.density_g_per_ml, data.piece_weight_g, data.barcode, data.source,
            data.source_ref, data.trust, name_key(data.name, data.brand, data.variant), user_id,
        ),
    )
    pid = cur.lastrowid
    brand_name = f"{data.brand} {data.name}" if data.brand and norm(data.brand) not in norm(data.name) else None
    add_aliases(conn, pid, [data.name, brand_name, *data.aliases])
    repo.log_action(conn, user_id, "product_create", "products", pid, None, {"name": data.name})
    return pid


_VALUE_FIELDS = ("kcal", "protein", "fat", "carbs", "basis", "source", "source_ref", "trust")


def update_values(conn: sqlite3.Connection, product_id: int, data: ProductData, user_id: int) -> int:
    """Replace nutrition values (e.g. a newer label). History is unaffected (snapshots)."""
    before = repo.row_dict(get(conn, product_id))
    new = {
        "kcal": data.per100.kcal, "protein": data.per100.protein, "fat": data.per100.fat,
        "carbs": data.per100.carbs, "basis": data.basis, "source": data.source,
        "source_ref": data.source_ref, "trust": data.trust,
    }
    conn.execute(
        "UPDATE products SET kcal=?, protein=?, fat=?, carbs=?, basis=?, source=?, source_ref=?, trust=?,"
        " updated_at=? WHERE id=?",
        (*new.values(), iso(utcnow()), product_id),
    )
    if data.barcode and not before.get("barcode"):
        conn.execute("UPDATE products SET barcode = ? WHERE id = ?", (data.barcode, product_id))
    add_aliases(conn, product_id, [data.name, *data.aliases])
    return repo.log_action(
        conn, user_id, "product_update", "products", product_id,
        {k: before[k] for k in _VALUE_FIELDS}, new,
    )


def find_local(
    conn: sqlite3.Connection,
    names: list[str | None],
    brand: str | None = None,
    variant: str | None = None,
    state: str | None = None,
    threshold: int = MATCH_THRESHOLD,
) -> tuple[sqlite3.Row, float] | None:
    """Best fuzzy match among non-archived products, or None below threshold.

    A given brand must match the product brand; differing variants (e.g. fat %)
    or raw/cooked states never match.
    """
    queries = [norm(n) for n in names if norm(n)]
    if not queries:
        return None
    rows = conn.execute(
        """SELECT p.*, GROUP_CONCAT(a.alias, char(31)) AS aliases
           FROM products p LEFT JOIN product_aliases a ON a.product_id = p.id
           WHERE p.archived = 0 GROUP BY p.id"""
    ).fetchall()
    nb, nv = norm(brand), norm(variant)
    best: tuple[sqlite3.Row, float] | None = None
    for row in rows:
        pb, pv = norm(row["brand"]), norm(row["variant"])
        if nb and (not pb or fuzz.ratio(nb, pb) < BRAND_THRESHOLD):
            continue
        if nv and pv and nv != pv:
            continue
        if state in ("raw", "cooked") and row["state"] in ("raw", "cooked") and state != row["state"]:
            continue
        candidates = [norm(row["name"])] + (row["aliases"].split("\x1f") if row["aliases"] else [])
        score = max(fuzz.token_sort_ratio(q, c) for q in queries for c in candidates if c)
        if score >= threshold and (best is None or score > best[1]):
            best = (row, score)
    return best


def recent(conn: sqlite3.Connection, limit: int = 20) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM products WHERE archived = 0 ORDER BY updated_at DESC, id DESC LIMIT ?", (limit,)
    ).fetchall()
