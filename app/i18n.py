"""Bot language (PROJECT §9, decision log 2026-12-05): one language per deployment, `BOT_LANGUAGE=ru|en`.

Source strings in the code are Russian and serve as message keys (gettext-style): `tr("Блюд пока нет.")`.
`en.EN` maps each of them to an English template; placeholders use `str.format` names.
A test checks that every `tr("...")` literal in `app/` has an English entry with the same placeholders.
"""

from __future__ import annotations

from typing import Literal

Language = Literal["ru", "en"]

_lang: Language = "ru"


def set_language(lang: Language) -> None:
    global _lang
    if lang not in ("ru", "en"):
        raise ValueError(f"unsupported language: {lang}")
    _lang = lang


def language() -> Language:
    return _lang


def variants(text: str) -> set[str]:
    """Both language versions of a button label: a keyboard sent before a language switch still works."""
    from app.i18n_en import EN
    return {text, EN.get(text, text)}


def tr(text: str, /, **kw: object) -> str:
    """Message in the bot language. `text` is the Russian source string (also the key)."""
    template = text
    if _lang == "en":
        from app.i18n_en import EN
        template = EN.get(text, text)
    return template.format(**kw) if kw else template
