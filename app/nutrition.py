"""Pure nutrition math. No I/O, no database, no AI.

All values of a product are "per 100 units of its basis" (basis = 'g' or 'ml').
See docs/PROJECT.md §7 for the rules implemented here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Iterable, Literal
from zoneinfo import ZoneInfo

Basis = Literal["g", "ml"]
Unit = Literal["g", "ml", "pcs"]

KJ_PER_KCAL = 4.184


class NutritionError(ValueError):
    """Base class for calculation errors that the bot must turn into a question."""


class NeedsDensity(NutritionError):
    pass


class NeedsPieceWeight(NutritionError):
    pass


class InvalidAmount(NutritionError):
    pass


@dataclass(frozen=True)
class Nutrients:
    kcal: float = 0.0
    protein: float = 0.0
    fat: float = 0.0
    carbs: float = 0.0

    def __add__(self, other: "Nutrients") -> "Nutrients":
        return Nutrients(
            self.kcal + other.kcal,
            self.protein + other.protein,
            self.fat + other.fat,
            self.carbs + other.carbs,
        )

    def scale(self, factor: float) -> "Nutrients":
        return Nutrients(
            self.kcal * factor,
            self.protein * factor,
            self.fat * factor,
            self.carbs * factor,
        )


ZERO = Nutrients()


# ---------- labels ----------

def kcal_from_kj(kj: float) -> float:
    return kj / KJ_PER_KCAL


def label_to_per100(
    values: Nutrients,
    basis: Literal["100g", "100ml", "serving"],
    serving_size: float | None = None,
) -> Nutrients:
    """Convert label values to 'per 100 g/ml'. For 'serving', serving_size is in g or ml."""
    if basis in ("100g", "100ml"):
        return values
    if basis == "serving":
        if serving_size is None or serving_size <= 0:
            raise InvalidAmount("serving size must be positive")
        return values.scale(100.0 / serving_size)
    raise InvalidAmount(f"unknown label basis: {basis}")


# ---------- amounts ----------

_UNIT_ALIASES: dict[str, tuple[float, Unit]] = {
    "g": (1, "g"), "gr": (1, "g"), "гр": (1, "g"), "г": (1, "g"),
    "kg": (1000, "g"), "кг": (1000, "g"),
    "ml": (1, "ml"), "мл": (1, "ml"),
    "l": (1000, "ml"), "л": (1000, "ml"),
    "pcs": (1, "pcs"), "шт": (1, "pcs"),
}


def normalize_unit(amount: float, unit: str) -> tuple[float, Unit]:
    """kg -> g, l -> ml. Raises InvalidAmount for unknown units or non-positive amounts."""
    key = unit.strip().lower().rstrip(".")
    if key not in _UNIT_ALIASES:
        raise InvalidAmount(f"unknown unit: {unit}")
    if amount <= 0:
        raise InvalidAmount("amount must be positive")
    factor, norm = _UNIT_ALIASES[key]
    return amount * factor, norm


def amount_in_basis(
    amount: float,
    unit: str,
    basis: Basis,
    density_g_per_ml: float | None = None,
    piece_weight_g: float | None = None,
) -> tuple[float, bool]:
    """Convert an amount to the product's basis units.

    Returns (amount_in_basis, approximate). Pieces are always approximate.
    g <-> ml only via density; never 1:1 silently.
    """
    value, u = normalize_unit(amount, unit)
    approximate = False
    if u == "pcs":
        if not piece_weight_g or piece_weight_g <= 0:
            raise NeedsPieceWeight("piece weight unknown")
        value, u = value * piece_weight_g, "g"
        approximate = True
    if u == basis:
        return value, approximate
    if not density_g_per_ml or density_g_per_ml <= 0:
        raise NeedsDensity(f"need density to convert {u} to {basis}")
    if u == "g" and basis == "ml":
        return value / density_g_per_ml, approximate
    return value * density_g_per_ml, approximate  # ml -> g


def grams_of(
    amount: float,
    unit: str,
    density_g_per_ml: float | None = None,
    piece_weight_g: float | None = None,
) -> float | None:
    """Mass in grams if it can be determined, else None (ml without density, pcs without weight)."""
    value, u = normalize_unit(amount, unit)
    if u == "g":
        return value
    if u == "pcs":
        return value * piece_weight_g if piece_weight_g and piece_weight_g > 0 else None
    return value * density_g_per_ml if density_g_per_ml and density_g_per_ml > 0 else None


def net_weight(gross: float, tare: float | None) -> float:
    net = gross - (tare or 0.0)
    if net <= 0:
        raise InvalidAmount("net weight must be positive (gross minus tare)")
    return net


def pieces_to_grams(count: float, piece_g: float) -> float:
    """Total grams of `count` pieces whose single weight the user stated ("2 яйца по 67 г")."""
    if count <= 0 or piece_g <= 0:
        raise InvalidAmount("piece count and piece weight must be positive")
    return count * piece_g


def for_amount(per100: Nutrients, amount_in_basis_units: float) -> Nutrients:
    """Nutrients for an amount. Negative amounts are allowed (dish losses)."""
    return per100.scale(amount_in_basis_units / 100.0)


# ---------- sums, dishes ----------

def sum_nutrients(items: Iterable[Nutrients]) -> Nutrients:
    total = ZERO
    for n in items:
        total = total + n
    return total


def raw_weight(grams: Iterable[float | None]) -> float | None:
    """Sum of ingredient grams; None if any ingredient mass is unknown."""
    total = 0.0
    for g in grams:
        if g is None:
            return None
        total += g
    return total


def dish_per100(totals: Nutrients, final_weight_g: float) -> Nutrients:
    if final_weight_g is None or final_weight_g <= 0:
        raise InvalidAmount("final weight must be positive")
    return totals.scale(100.0 / final_weight_g)


def remaining_weight(final_weight_g: float, portions_g: Iterable[float]) -> float:
    """May be negative (portions exceed dish weight); clamp only when displaying."""
    return final_weight_g - sum(portions_g)


# ---------- validation ----------

@dataclass
class Validation:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def atwater_kcal(n: Nutrients) -> float:
    return 4 * n.protein + 4 * n.carbs + 9 * n.fat


def validate_per100(n: Nutrients) -> Validation:
    v = Validation()
    for name in ("kcal", "protein", "fat", "carbs"):
        if getattr(n, name) < 0:
            v.errors.append(f"{name} < 0")
    for name in ("protein", "fat", "carbs"):
        if getattr(n, name) > 100:
            v.errors.append(f"{name} > 100 per 100")
    if n.protein + n.fat + n.carbs > 105:
        v.errors.append("protein+fat+carbs > 105 per 100")
    if n.kcal > 950:
        v.errors.append("kcal > 950 per 100")
    if v.ok:
        diff = abs(n.kcal - atwater_kcal(n))
        if diff > max(0.2 * n.kcal, 15):
            v.warnings.append("kcal does not match 4/4/9 estimate")
    return v


# ---------- scale display ----------

_SCALE_RE = re.compile(
    r"^\s*(\d+(?:[.,]\d+)?)\s*(g|gr|гр|г|kg|кг|ml|мл|l|л)?\.?\s*$",
    re.IGNORECASE,
)


def parse_scale(raw: str | None) -> tuple[float, Literal["g", "ml"]] | None:
    """Parse a verbatim scale display, e.g. '1,250 kg' -> (1250.0, 'g').

    Returns None when the value has no unit, is negative/zero, or cannot be parsed.
    """
    if not raw:
        return None
    text = raw.replace(" ", " ").strip()
    m = _SCALE_RE.match(text)
    if not m or not m.group(2):
        return None
    number = float(m.group(1).replace(",", "."))
    if number <= 0:
        return None
    value, unit = normalize_unit(number, m.group(2))
    return value, unit  # type: ignore[return-value]


# ---------- days, goals, stats ----------

def local_date(moment: datetime, day_start_hour: int, tz: str | ZoneInfo = "Europe/Riga") -> date:
    """Local 'diary day': food eaten before day_start_hour belongs to the previous day."""
    if moment.tzinfo is None:
        raise ValueError("moment must be timezone-aware")
    zone = ZoneInfo(tz) if isinstance(tz, str) else tz
    local = moment.astimezone(zone)
    return (local - timedelta(hours=day_start_hour)).date()


def remaining_to_goal(goal: float | None, eaten: float) -> float | None:
    return None if goal is None else goal - eaten


def average_of_days(day_totals: dict[date, Nutrients]) -> Nutrients | None:
    """Average over days that have at least one entry (callers pass only such days)."""
    if not day_totals:
        return None
    return sum_nutrients(day_totals.values()).scale(1.0 / len(day_totals))
