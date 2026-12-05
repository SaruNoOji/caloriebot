"""USDA FoodData Central search (Foundation + SR Legacy), docs/PROJECT.md §6, step 4.

The AI only picks an fdcId from these candidates; numbers come from USDA.
The API key must never appear in logs or exception messages.
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from app.lookup.types import ExternalFood, ExternalLookupError
from app.nutrition import Nutrients, kcal_from_kj, validate_per100

URL = "https://api.nal.usda.gov/fdc/v1/foods/search"

PROTEIN, FAT, CARBS = "203", "204", "205"
# Energy in kcal, by preference: 208 Energy, 958 Atwater Specific, 957 Atwater General.
KCAL_NUMBERS = ("208", "958", "957")
KJ_NUMBER = "268"


@dataclass(frozen=True)
class UsdaCandidate:
    fdc_id: int
    description: str
    data_type: str
    per100: Nutrients  # per 100 g


def _values(food_nutrients: list) -> dict[tuple[str, str], float]:
    """(nutrientNumber, UNIT) -> value."""
    out: dict[tuple[str, str], float] = {}
    for item in food_nutrients or []:
        if not isinstance(item, dict):
            continue
        number, unit, value = item.get("nutrientNumber"), item.get("unitName"), item.get("value")
        if not isinstance(number, str) or not isinstance(unit, str):
            continue
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            continue
        out.setdefault((number, unit.upper()), float(value))
    return out


def _parse(food: dict) -> UsdaCandidate | None:
    values = _values(food.get("foodNutrients"))
    kcal = next((values[(n, "KCAL")] for n in KCAL_NUMBERS if (n, "KCAL") in values), None)
    if kcal is None and (KJ_NUMBER, "KJ") in values:
        kcal = kcal_from_kj(values[(KJ_NUMBER, "KJ")])
    protein = values.get((PROTEIN, "G"))
    fat = values.get((FAT, "G"))
    carbs = values.get((CARBS, "G"))
    if kcal is None or protein is None or fat is None or carbs is None:
        return None

    per100 = Nutrients(kcal=kcal, protein=protein, fat=fat, carbs=carbs)
    if not validate_per100(per100).ok:
        return None
    fdc_id, description = food.get("fdcId"), food.get("description")
    if not isinstance(fdc_id, int) or not isinstance(description, str):
        return None
    return UsdaCandidate(
        fdc_id=fdc_id,
        description=description,
        data_type=str(food.get("dataType") or ""),
        per100=per100,
    )


async def search(
    client: httpx.AsyncClient, query: str, api_key: str, page_size: int = 8
) -> list[UsdaCandidate]:
    """Candidates with complete, sane nutrients; [] if nothing found.

    Raises ExternalLookupError when the service fails (incl. 403 bad key).
    """
    params = {
        "query": query,
        "dataType": "Foundation,SR Legacy",
        "pageSize": page_size,
        "api_key": api_key,
    }
    # Exceptions are re-raised `from None` with our own text: httpx messages
    # and tracebacks would contain the request URL with the api_key.
    try:
        resp = await client.get(URL, params=params)
    except httpx.TimeoutException:
        raise ExternalLookupError("USDA: timeout") from None
    except httpx.HTTPError as exc:
        raise ExternalLookupError(f"USDA: {type(exc).__name__}") from None

    if resp.status_code != 200:
        raise ExternalLookupError(f"USDA: HTTP {resp.status_code}")
    try:
        data = resp.json()
    except ValueError:
        raise ExternalLookupError("USDA: invalid JSON") from None

    foods = data.get("foods") if isinstance(data, dict) else None
    candidates = (_parse(f) for f in foods or [] if isinstance(f, dict))
    return [c for c in candidates if c is not None]


def to_external(c: UsdaCandidate) -> ExternalFood:
    return ExternalFood(
        name=c.description,
        brand=None,
        basis="g",
        per100=c.per100,
        source="usda",
        source_ref=str(c.fdc_id),
        warnings=tuple(validate_per100(c.per100).warnings),
    )
