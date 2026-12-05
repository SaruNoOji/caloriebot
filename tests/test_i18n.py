"""BOT_LANGUAGE (app/i18n.py): every message key has an English version, and the English bot speaks English."""

from __future__ import annotations

import ast
import re
import string
from pathlib import Path

import pytest

from app import i18n
from app.ai import prompts
from app.bot import handlers, render
from app.bot.router import edit_row
from app.i18n import tr
from app.i18n_en import EN
from app.portions import SIZE_LABEL
from tests.conftest import EMPTY, NOW, U1, final, item, result, seed

CYR = re.compile(r"[А-Яа-яЁё]")
APP = Path(__file__).resolve().parent.parent / "app"


def _code_keys() -> set[str]:
    """Literal first arguments of tr(...) in app/, plus constants translated at their use site."""
    keys: set[str] = set()
    for f in APP.rglob("*.py"):
        for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "tr"
                    and n.args and isinstance(n.args[0], ast.Constant)):
                keys.add(n.args[0].value)
    from app.main import COMMANDS
    keys |= set(render.SOURCE_LABEL.values()) | set(render.WEEKDAYS) | set(SIZE_LABEL.values()) | {render.HELP}
    keys |= {handlers.BTN_TODAY, handlers.BTN_WEEK, handlers.BTN_DISHES, handlers.BTN_UNDO}
    keys |= {d for _, d in COMMANDS}
    return keys


def _fields(template: str) -> list[str]:
    return sorted(f"{name}:{spec}" for _, name, spec, _ in string.Formatter().parse(template) if name is not None)


@pytest.fixture
def english():
    i18n.set_language("en")
    yield
    i18n.set_language("ru")


def test_every_key_has_english_with_same_placeholders():
    keys = _code_keys()
    missing = sorted(k for k in keys if k not in EN)
    assert not missing, f"no English text for: {missing}"
    for k in keys:
        assert _fields(EN[k]) == _fields(k), k
        assert not CYR.search(EN[k]), k


def test_no_unused_english_entries():
    assert sorted(set(EN) - _code_keys()) == []


def test_russian_is_default_and_unchanged():
    assert i18n.language() == "ru"
    assert tr("Нечего отменять.") == "Нечего отменять."
    assert tr("Сколько грамм «{name}»?", name="плов") == "Сколько грамм «плов»?"


def test_english_translation_and_formatting(english):
    assert tr("Сколько грамм «{name}»?", name="pilaf") == "How many grams of “pilaf”?"
    assert edit_row() == [("✏️ Edit", "ed"), ("↩️ Undo", "u")]
    assert handlers.variants(handlers.BTN_TODAY) == {"Сегодня", "Today"}  # old keyboards keep working


def test_unknown_language_rejected():
    with pytest.raises(ValueError):
        i18n.set_language("de")  # type: ignore[arg-type]


def test_prompt_asks_for_names_in_bot_language(english):
    assert "short English name" in prompts.extract_system() and "short English `question`" in prompts.extract_system()
    assert "{LANGUAGE}" not in prompts.extract_system()
    assert not CYR.search(prompts.transcribe_hint())
    i18n.set_language("ru")
    assert "short Russian name" in prompts.extract_system()


async def test_english_bot_replies_in_english(router, ai, conn, english):
    seed(conn, "banana", 89, 1.1, 0.3, 22.8)
    ai.results.append(result("log_food", [item("banana", quantity=130, unit="g")]))
    reply = await router.handle_batch(U1, EMPTY, NOW)
    assert "116 kcal" in reply.text and "Today" in reply.text
    assert not CYR.search(reply.text), reply.text
    assert all(not CYR.search(t) for row in reply.buttons for t, _ in row)


async def test_english_cooking_flow(router, ai, conn, english):
    seed(conn, "pasta", 350, 12, 1.5, 70)
    for res in (result("cook_start", dish_name="pasta bake"),
                result("cook_add", [item("pasta", quantity=500, unit="g")]),
                result("cook_finish", final_weight=final(1200))):
        ai.results.append(res)
        reply = await router.handle_batch(U1, EMPTY, NOW)
        assert not CYR.search(reply.text), reply.text
    assert "is ready" in reply.text and "Per 100 g" in reply.text
