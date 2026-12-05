"""Open Food Facts lookup by barcode (docs/PROJECT.md §6, step 2)."""

from __future__ import annotations

import re
from typing import Literal

import httpx

from app.lookup.types import ExternalFood, ExternalLookupError
from app.nutrition import Nutrients, kcal_from_kj, validate_per100

URL = "https://world.openfoodfacts.org/api/v2/product/{barcode}.json"
FIELDS = (
    "product_name,product_name_lv,product_name_ru,product_name_en,"
    "brands,nutriments,quantity,nutrition_data_per"
)
NAME_KEYS = ("product_name", "product_name_lv", "product_name_ru", "product_name_en")

_BARCODE_RE = re.compile(r"[0-9]{8,14}")
# "1 l", "500 ml", "33cl", "1,5 L", "6 x 330 ml"; not "1 lb"
_VOLUME_RE = re.compile(r"\d\s*(ml|cl|dl|l|мл|л)\b", re.IGNORECASE)


def _number(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)  # OFF sometimes sends numbers as strings
    except (TypeError, ValueError):
        return None


def _kcal(nutriments: dict) -> float | None:
    kcal = _number(nutriments.get("energy-kcal_100g"))
    if kcal is not None:
        return kcal
    kj = _number(nutriments.get("energy-kj_100g"))
    if kj is None:
        kj = _number(nutriments.get("energy_100g"))  # "energy" is in kJ
    return None if kj is None else kcal_from_kj(kj)


def _basis(quantity: object) -> Literal["g", "ml"]:
    return "ml" if isinstance(quantity, str) and _VOLUME_RE.search(quantity) else "g"


async def fetch_by_barcode(
    client: httpx.AsyncClient, barcode: str, user_agent: str
) -> ExternalFood | None:
    """Product by barcode, or None if unknown / incomplete / fails sanity check.

    Raises ExternalLookupError when the service itself fails.
    """
    barcode = barcode.strip()
    if not _BARCODE_RE.fullmatch(barcode):
        return None

    try:
        resp = await client.get(
            URL.format(barcode=barcode),
            params={"fields": FIELDS},
            headers={"User-Agent": user_agent},
        )
    except httpx.TimeoutException:
        raise ExternalLookupError("Open Food Facts: timeout") from None
    except httpx.HTTPError as exc:
        raise ExternalLookupError(f"Open Food Facts: {type(exc).__name__}") from None

    if resp.status_code == 404:
        return None
    if resp.status_code != 200:
        raise ExternalLookupError(f"Open Food Facts: HTTP {resp.status_code}")
    try:
        data = resp.json()
    except ValueError:
        raise ExternalLookupError("Open Food Facts: invalid JSON") from None

    if not isinstance(data, dict) or data.get("status") != 1:
        return None
    product = data.get("product") or {}
    nutriments = product.get("nutriments") or {}

    kcal = _kcal(nutriments)
    protein = _number(nutriments.get("proteins_100g"))
    fat = _number(nutriments.get("fat_100g"))
    carbs = _number(nutriments.get("carbohydrates_100g"))
    if kcal is None or protein is None or fat is None or carbs is None:
        return None  # incomplete data is not usable

    per100 = Nutrients(kcal=kcal, protein=protein, fat=fat, carbs=carbs)
    check = validate_per100(per100)
    if not check.ok:
        return None

    name = next(
        (product[k].strip() for k in NAME_KEYS
         if isinstance(product.get(k), str) and product[k].strip()),
        "",
    )
    brand = product.get("brands")
    brand = brand.strip() if isinstance(brand, str) and brand.strip() else None

    return ExternalFood(
        name=name,
        brand=brand,
        basis=_basis(product.get("quantity")),
        per100=per100,
        source="off",
        source_ref=barcode,
        barcode=barcode,
        warnings=tuple(check.warnings),
    )
