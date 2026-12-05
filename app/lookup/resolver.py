"""Nutrition lookup order (PROJECT §6): label → barcode (local, OFF) → local DB → USDA → ask."""

from __future__ import annotations

import logging
import re
import sqlite3
from dataclasses import dataclass, field

import httpx

from app.ai.client import AIClient, AIError, BudgetExceeded
from app.ai.schemas import FoodItem
from app.config import Settings
from app.i18n import tr
from app.lookup import off, usda
from app.lookup.types import ExternalLookupError
from app.nutrition import (
    NutritionError, Nutrients, kcal_from_kj, label_to_per100, validate_per100,
)
from app.services import products
from app.services.products import ProductData
from app.textnorm import norm

log = logging.getLogger(__name__)


@dataclass
class Resolved:
    product: sqlite3.Row
    created: bool = False
    updated: bool = False
    action_ids: list[int] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    previous: Nutrients | None = None  # values before a label update (shown to the user)


@dataclass
class NotFound:
    """No trustworthy data: ask for a label photo or offer an explicit approximate estimate."""
    reason: str


@dataclass
class Invalid:
    reason: str


def gtin_ok(code: str) -> bool:
    """GS1 check digit for GTIN-8/12/13/14 (weights 3,1,3,... from the right, check digit excluded)."""
    if not re.fullmatch(r"[0-9]{8}|[0-9]{12,14}", code):
        return False
    body = [int(c) for c in reversed(code[:-1])]
    total = sum(d * (3 if i % 2 == 0 else 1) for i, d in enumerate(body))
    return (10 - total % 10) % 10 == int(code[-1])


def _barcode(value: str | None) -> str | None:
    """Barcode digits if they form a valid GTIN. A misread digit (seen in eval: one digit dropped by the
    model) fails the check digit -> None, so lookup falls back to the name instead of a wrong product."""
    if not value:
        return None
    code = re.sub(r"[\s-]", "", value)
    if gtin_ok(code):
        return code
    log.info("barcode ignored: invalid GTIN check digit")
    return None


def with_brand(brand: str | None, name: str) -> str:
    """Stored/displayed product name: "Game Changer энергетический напиток", not just "энергетический напиток"."""
    if brand and norm(brand) not in norm(name):
        return f"{brand} {name}"
    return name


def label_data(item: FoodItem) -> ProductData | Invalid | None:
    """Product data from a readable label, Invalid if values are implausible, None if incomplete."""
    lab = item.label
    if lab is None or lab.protein is None or lab.fat is None or lab.carbs is None:
        return None
    kcal = lab.kcal if lab.kcal is not None else (kcal_from_kj(lab.kj) if lab.kj is not None else None)
    if kcal is None:
        return None
    try:
        per100 = label_to_per100(Nutrients(kcal, lab.protein, lab.fat, lab.carbs), lab.basis, lab.serving_size)
    except NutritionError:
        return None
    v = validate_per100(per100)
    if not v.ok:
        return Invalid(tr("значения на этикетке не проходят проверку (") + "; ".join(v.errors) + ")")
    basis = "ml" if lab.basis == "100ml" or (lab.basis == "serving" and lab.serving_unit == "ml") else "g"
    return ProductData(
        name=with_brand(item.brand, item.name), per100=per100, source="label", trust="verified", basis=basis,
        brand=item.brand, variant=item.variant, state=item.state, barcode=_barcode(item.barcode),
        aliases=[item.name, item.name_en],
    )


def _differs(row: sqlite3.Row, data: ProductData) -> bool:
    old = products.per100_of(row)
    new = data.per100
    return any(abs(a - b) > max(0.01 * abs(b), 0.05) for a, b in
               ((old.kcal, new.kcal), (old.protein, new.protein), (old.fat, new.fat), (old.carbs, new.carbs))) \
        or row["basis"] != data.basis


class Resolver:
    def __init__(self, conn: sqlite3.Connection, http: httpx.AsyncClient, settings: Settings, ai: AIClient):
        self.conn, self.http, self.s, self.ai = conn, http, settings, ai

    async def resolve(
        self, item: FoodItem, user_id: int, photo_barcode: str | None = None
    ) -> Resolved | NotFound | Invalid:
        conn = self.conn
        barcode = _barcode(photo_barcode) or _barcode(item.barcode)
        names = [item.name, item.name_en, f"{item.brand} {item.name}" if item.brand else None]

        # 1. Label from the user has priority over everything else.
        data = label_data(item)
        if isinstance(data, Invalid):
            return data
        if data is not None:
            data.barcode = barcode
            # Overwriting a shared product needs a barcode match or a near-exact name match.
            existing = (products.by_barcode(conn, barcode) if barcode else None) or self._local(
                item, names, threshold=products.OVERWRITE_THRESHOLD)
            if existing is not None:
                if _differs(existing, data) or existing["trust"] != "verified":
                    previous = products.per100_of(existing)
                    aid = products.update_values(conn, existing["id"], data, user_id)
                    return Resolved(products.get(conn, existing["id"]), updated=True, action_ids=[aid],
                                    previous=previous)
                return Resolved(existing)
            pid = products.create(conn, data, user_id)
            return Resolved(products.get(conn, pid), created=True)

        # 2. Barcode: local, then Open Food Facts.
        if barcode:
            row = products.by_barcode(conn, barcode)
            if row is not None:
                return Resolved(row)
            try:
                ext = await off.fetch_by_barcode(self.http, barcode, self.s.off_user_agent)
            except ExternalLookupError as e:
                log.warning("OFF lookup failed: %s", e)
                ext = None
            if ext is not None:
                pid = products.create(conn, ProductData(
                    name=with_brand(item.brand or ext.brand, item.name or ext.name), per100=ext.per100,
                    source="off", trust="external",
                    basis=ext.basis, brand=item.brand or ext.brand, variant=item.variant, state=item.state,
                    source_ref=barcode, barcode=barcode, aliases=[item.name, ext.name, item.name_en],
                ), user_id)
                return Resolved(products.get(conn, pid), created=True, warnings=list(ext.warnings))

        # 3. Local shared base.
        row = self._local(item, names)
        if row is not None:
            return Resolved(row)

        # 4. Generic food: USDA, the model only picks among real candidates.
        if not item.brand and item.name_en:
            created = await self._from_usda(item, user_id)
            if created is not None:
                return created

        return NotFound(tr("нет данных о КБЖУ"))

    def _local(self, item: FoodItem, names: list[str | None], threshold: int | None = None) -> sqlite3.Row | None:
        match = products.find_local(self.conn, names, item.brand, item.variant, item.state,
                                    threshold or products.MATCH_THRESHOLD)
        return match[0] if match else None

    async def _from_usda(self, item: FoodItem, user_id: int) -> Resolved | None:
        query = item.name_en + (" raw" if item.state == "raw" and "raw" not in item.name_en.lower() else "")
        try:
            candidates = await usda.search(self.http, query, self.s.usda_api_key.get_secret_value())
        except ExternalLookupError as e:
            log.warning("USDA lookup failed: %s", e)
            return None
        if not candidates:
            return None
        try:
            fdc_id = await self.ai.choose_usda(
                f"{item.name_en} (state: {item.state}; russian: {item.name})",
                [(c.fdc_id, c.description) for c in candidates], user_id,
            )
        except BudgetExceeded:
            raise
        except AIError as e:  # fall back to "send a label" instead of failing the whole batch
            log.warning("USDA choice failed: %s", e)
            return None
        chosen = next((c for c in candidates if c.fdc_id == fdc_id), None)
        if chosen is None:
            return None
        ext = usda.to_external(chosen)
        pid = products.create(self.conn, ProductData(
            name=item.name, per100=ext.per100, source="usda", trust="external", basis="g",
            variant=item.variant, state=item.state, source_ref=ext.source_ref,
            aliases=[item.name_en, ext.name],
        ), user_id)
        return Resolved(products.get(self.conn, pid), created=True, warnings=list(ext.warnings))

    async def estimate(self, item: FoodItem, user_id: int) -> Resolved | Invalid:
        """Explicitly requested approximate values (trust=approximate, always shown with ≈)."""
        desc = " ".join(x for x in (item.brand, item.name, item.variant, f"({item.name_en})") if x)
        est = await self.ai.estimate(desc, user_id)
        per100 = Nutrients(est.kcal, est.protein, est.fat, est.carbs)
        v = validate_per100(per100)
        if not v.ok:
            return Invalid(tr("оценка не прошла проверку"))
        pid = products.create(self.conn, ProductData(
            name=with_brand(item.brand, item.name), per100=per100, source="estimate", trust="approximate",
            basis=est.basis, brand=item.brand, variant=item.variant, state=item.state,
            aliases=[item.name, item.name_en],
        ), user_id)
        return Resolved(products.get(self.conn, pid), created=True)
