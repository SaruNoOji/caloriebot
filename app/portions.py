"""Standard piece weights for foods people rarely weigh (PROJECT §7.2). A code table, not AI.

Weights are the edible part, in grams. Results are always shown as approximate ("≈").
- Eggs: EU size classes by weight in shell (S < 53, M 53–63, L 63–73, XL ≥ 73 g),
  class midpoint minus ~12 % shell.
- Fruit: USDA FoodData Central household portions (edible part), small / medium / large.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.textnorm import norm

SIZE_LABEL = {"small": "мелкий (S)", "medium": "средний (M)", "large": "крупный (L)", "xl": "очень крупный (XL)"}


@dataclass(frozen=True)
class StandardPiece:
    kind: str          # what was matched, e.g. "яйцо"
    size: str          # small | medium | large | xl
    grams: float       # edible weight of one piece
    size_assumed: bool  # size not stated by the user -> medium


# (kind, name pattern, exclusions, weights). Order matters: "mandarin orange" must hit mandarin first.
_TABLE: list[tuple[str, str, str, dict[str, float]]] = [
    ("яйцо", r"\b(яйц|яиц|яйк|яичк|egg)",
     r"перепел|quail|порош|powder|белок|белк|желт|white|yolk|eggplant|лапш|noodle|майонез|mayo",
     {"small": 43, "medium": 51, "large": 60, "xl": 69}),
    ("мандарин", r"\b(мандарин|клементин|tangerine|mandarin|clementine)",
     r"сок|juice|консерв|canned|syrup|сироп",
     {"small": 76, "medium": 88, "large": 120}),
    ("апельсин", r"\b(апельсин|orange)",
     r"сок|juice|цукат|candied|джем|jam|marmalade|мармелад",
     {"small": 96, "medium": 131, "large": 184}),
    ("банан", r"\b(банан|banana)",
     r"чипс|chips|хлеб|bread|сушен|вялен|dried|пюре|puree|кекс|cake|смузи|smoothie",
     {"small": 101, "medium": 118, "large": 136}),
    ("яблоко", r"\b(яблок|apple)",
     r"сок|juice|пюре|puree|сушен|вялен|dried|чипс|chips|пирог|pie|уксус|vinegar|джем|jam|повидл|sauce",
     {"small": 149, "medium": 182, "large": 223}),
]

# Checked in order: "очень крупные" before "крупные", "небольшие" before "большие".
_SIZES: list[tuple[str, str]] = [
    ("xl", r"\bxl\b|очень крупн|extra large|отборн"),
    ("small", r"мелк|маленьк|небольш|\bsmall\b|\bs\b"),
    ("large", r"крупн|больш|\blarge\b|\bbig\b|\bl\b"),
    ("medium", r"средн|\bmedium\b|\bm\b"),
]


# "по 67 г", "каждое 67 г", "67 г каждое", "67г за штуку", "67 g each"
_NUM = r"(\d+(?:[.,]\d+)?)"
_GRAMS = r"\s*(?:г|гр|грамм\w*|g)\b"
_PIECE_WEIGHT = [
    re.compile(r"(?:\bпо|кажд\w*)\s*" + _NUM + _GRAMS),
    re.compile(_NUM + _GRAMS + r"\s*(?:кажд\w*|за\s*(?:штук\w*|шт)\b|each\b)"),
]


def piece_weight_in_text(text: str | None) -> float | None:
    """Weight of one piece stated in the user's own text, or None (fallback if the model missed it)."""
    t = (text or "").lower()
    for pattern in _PIECE_WEIGHT:
        m = pattern.search(t)
        if m:
            value = float(m.group(1).replace(",", "."))
            return value if value > 0 else None
    return None


def size_of(text: str | None) -> str | None:
    t = norm(text)
    for size, pattern in _SIZES:
        if t and re.search(pattern, t):
            return size
    return None


def standard_piece(names: list[str | None], hint: str | None = None) -> StandardPiece | None:
    """Standard weight of one piece for a product known by `names` (name + aliases), or None.

    `hint` is the user's wording (item name/variant, message text) to find the size in.
    """
    text = " ".join(norm(n) for n in names if n)
    if not text:
        return None
    for kind, pattern, exclude, weights in _TABLE:
        if re.search(pattern, text) and not re.search(exclude, text):
            size = size_of(hint)
            assumed = size is None
            size = size or "medium"
            if size not in weights:  # XL exists only for eggs
                size = "large"
            return StandardPiece(kind, size, weights[size], assumed)
    return None
