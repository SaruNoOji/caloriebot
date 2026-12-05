"""Common types for external nutrition sources (Open Food Facts, USDA FDC)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from app.nutrition import Nutrients


class ExternalLookupError(Exception):
    """The external service failed (timeout, network, 429, 5xx, bad key).

    "Not found" is NOT an error: clients return None / [] for it.
    Messages never contain API keys.
    """


@dataclass(frozen=True)
class ExternalFood:
    name: str  # as given by the source
    brand: str | None
    basis: Literal["g", "ml"]
    per100: Nutrients
    source: Literal["off", "usda"]
    source_ref: str  # barcode for OFF, fdcId (str) for USDA
    barcode: str | None = None
    warnings: tuple[str, ...] = ()  # validate_per100 warnings
