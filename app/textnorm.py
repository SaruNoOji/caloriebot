"""Name normalization for product/dish matching."""

from __future__ import annotations

import re

_PUNCT_RE = re.compile(r"[^\w%.,\s-]", re.UNICODE)
_SPACE_RE = re.compile(r"\s+")


def norm(text: str | None) -> str:
    if not text:
        return ""
    t = text.lower().replace("ё", "е")
    t = _PUNCT_RE.sub(" ", t)
    t = t.replace(",", ".")
    return _SPACE_RE.sub(" ", t).strip()


def name_key(name: str, brand: str | None = None, variant: str | None = None) -> str:
    return "|".join((norm(brand), norm(name), norm(variant)))
