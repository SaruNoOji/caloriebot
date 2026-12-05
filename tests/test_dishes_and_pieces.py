"""Fixes from the first live test (2026-11-28): second phone joins the dish, standard piece weights,
no "how much" loop, dish card (weight, rename, remove ingredient, delete)."""

from __future__ import annotations

import pytest

from app import repo
from app.bot.router import Batch
from app.portions import standard_piece
from app.services import cooking, products
from tests.conftest import EMPTY, NOW, U1, U2, final, item, result, seed


def entries(conn, uid):
    return conn.execute(
        "SELECT * FROM diary_entries WHERE user_id = ? AND deleted_at IS NULL ORDER BY id", (uid,)
    ).fetchall()


async def run(router, ai, uid, res, batch=EMPTY, now=NOW):
    ai.results.append(res)
    return await router.handle_batch(uid, batch, now)


def buttons(reply):
    return [data for row in reply.buttons for _, data in row]


# ---------- cooking from two phones ----------

async def test_second_phone_is_asked_and_joins_on_yes(router, ai, conn):
    seed(conn, "курица", 110, 23, 1.5, 0)
    seed(conn, "макароны", 350, 12, 1.5, 70)
    await run(router, ai, U1, result("cook_start", [item("курица", quantity=500, unit="g")], dish_name="паста"))
    did = cooking.active_for(conn, U1)["id"]
    ask = await run(router, ai, U2, result("cook_add", [item("макароны", quantity=200, unit="g")]))
    assert "Добавить «макароны» в блюдо" in ask.text
    assert cooking.active_for(conn, U2) is None and len(cooking.ingredients(conn, did)) == 1  # nothing yet

    join = [d for d in buttons(ask) if d.startswith("cj:")][0]
    reply = await router.on_callback(U2, join, 900, NOW)
    assert cooking.active_for(conn, U2)["id"] == did
    assert [i["name"] for i in cooking.ingredients(conn, did)] == ["курица", "макароны"]
    assert "Присоединился к «паста»" in reply.text and "макароны 200 г" in reply.text

    repo.attach_bot_message(conn, reply.action_ids, 901)
    await router.on_callback(U2, "u", 901, NOW)  # undo removes the ingredient and the join
    assert cooking.active_for(conn, U2) is None and len(cooking.ingredients(conn, did)) == 1


async def test_snack_at_work_goes_to_own_diary_on_no(router, ai, conn):
    # he cooks at home, she logs a snack at work: it must not end up in his dish
    seed(conn, "курица", 110, 23, 1.5, 0)
    seed(conn, "йогурт", 60, 10, 0.5, 4)
    await run(router, ai, U1, result("cook_start", [item("курица", quantity=500, unit="g")], dish_name="суп"))
    did = cooking.active_for(conn, U1)["id"]
    ask = await run(router, ai, U2, result("cook_add", [item("йогурт", quantity=150, unit="g")]))
    diary_btn = [d for d in buttons(ask) if d.startswith("cd:")][0]
    reply = await router.on_callback(U2, diary_btn, 902, NOW)
    assert [e["name"] for e in entries(conn, U2)] == ["йогурт"] and "Сегодня" in reply.text
    assert cooking.active_for(conn, U2) is None and len(cooking.ingredients(conn, did)) == 1
    again = await router.on_callback(U2, diary_btn, 902, NOW)  # double press
    assert "неактуален" in again.text and len(entries(conn, U2)) == 1


async def test_partner_food_read_as_log_food_still_asks(router, ai, conn):
    # live bug: "йогурт 200 г" while he cooked -> the model chose log_food -> no question was asked
    seed(conn, "йогурт", 60, 10, 0.5, 4)
    await run(router, ai, U1, result("cook_start", dish_name="пельмени домашние"))
    ask = await run(router, ai, U2, result("log_food", [item("йогурт", quantity=200, unit="g")]),
                    batch=Batch(["йогурт 200 г"], []))
    assert "Добавить «йогурт» в блюдо" in ask.text and entries(conn, U2) == []
    await router.on_callback(U2, [d for d in buttons(ask) if d.startswith("cd:")][0], 903, NOW)
    assert [e["name"] for e in entries(conn, U2)] == ["йогурт"]


@pytest.mark.parametrize("text", ["съела йогурт 200 г", "на обед йогурт 200 г", "выпила йогурт 200 г"])
async def test_partner_says_she_ate_it_no_question(router, ai, conn, text):
    seed(conn, "йогурт", 60, 10, 0.5, 4)
    await run(router, ai, U1, result("cook_start", dish_name="пельмени"))
    reply = await run(router, ai, U2, result("log_food", [item("йогурт", quantity=200, unit="g")]),
                      batch=Batch([text], []))
    assert not buttons(reply) or not any(d.startswith("cd:") for d in buttons(reply))
    assert [e["name"] for e in entries(conn, U2)] == ["йогурт"]


async def test_no_question_when_nobody_cooks_or_for_the_cook(router, ai, conn):
    seed(conn, "йогурт", 60, 10, 0.5, 4)
    await run(router, ai, U2, result("log_food", [item("йогурт", quantity=200, unit="g")]),
              batch=Batch(["йогурт 200 г"], []))
    assert len(entries(conn, U2)) == 1  # nobody cooks
    await run(router, ai, U1, result("cook_start", dish_name="пельмени"))
    await run(router, ai, U1, result("log_food", [item("йогурт", quantity=200, unit="g")]),
              batch=Batch(["йогурт 200 г"], []))
    assert len(entries(conn, U1)) == 1  # the cook himself: his intent is executed as is


async def test_typed_no_answer_logs_to_diary(router, ai, conn):
    seed(conn, "йогурт", 60, 10, 0.5, 4)
    await run(router, ai, U1, result("cook_start", dish_name="суп"))
    await run(router, ai, U2, result("cook_add", [item("йогурт", quantity=150, unit="g")]))
    await run(router, ai, U2, result("answer"), batch=Batch(["нет, это я съела"], []))
    assert [e["name"] for e in entries(conn, U2)] == ["йогурт"]


async def test_second_phone_can_finish_the_only_cooking_dish(router, ai, conn):
    seed(conn, "курица", 110, 23, 1.5, 0)
    await run(router, ai, U1, result("cook_start", [item("курица", quantity=500, unit="g")], dish_name="суп"))
    reply = await run(router, ai, U2, result("cook_finish", final_weight=final(450)))
    dish = conn.execute("SELECT * FROM dishes").fetchone()
    assert dish["status"] == "done" and dish["final_weight_g"] == 450 and "готово" in reply.text


async def test_several_cooking_dishes_offer_each_plus_diary(router, ai, conn):
    seed(conn, "лук", 40, 1.1, 0.1, 9.3)
    await run(router, ai, U1, result("cook_start", dish_name="паста"))
    await run(router, ai, U2, result("cook_start", dish_name="суп"))
    conn.execute("UPDATE users SET active_dish_id = NULL WHERE telegram_id = ?", (U2,))
    reply = await run(router, ai, U2, result("cook_add", [item("лук", quantity=100, unit="g")]))
    assert len([b for b in buttons(reply) if b.startswith("cj:")]) == 2
    assert len([b for b in buttons(reply) if b.startswith("cd:")]) == 1
    assert conn.execute("SELECT COUNT(*) FROM dish_ingredients").fetchone()[0] == 0
    await run(router, ai, U2, result("answer"), batch=Batch(["да"], []))  # ambiguous with 2 dishes
    assert conn.execute("SELECT COUNT(*) FROM dish_ingredients").fetchone()[0] == 0


# ---------- every bot question is remembered (pending) ----------

async def test_start_cooking_without_name_asks_and_uses_next_text(router, ai, conn):
    # live bug: "начинаю готовить" -> "Что готовите?" -> "пельмени домашние" became a diary entry
    ask = await run(router, ai, U1, result("cook_start"))
    assert "Что готовим?" in ask.text and cooking.active_for(conn, U1) is None
    calls = len(ai.calls)
    reply = await router.handle_batch(U1, Batch(["пельмени домашние"], []), NOW)
    assert len(ai.calls) == calls  # the name is the user's text: no AI call, no misreading
    assert cooking.active_for(conn, U1)["name"] == "пельмени домашние" and "Начали" in reply.text
    assert entries(conn, U1) == [] and repo.get_pending(conn, U1) is None


async def test_start_without_name_keeps_ingredients_from_the_same_message(router, ai, conn):
    seed(conn, "мука", 364, 10, 1, 76)
    await run(router, ai, U1, result("cook_start", [item("мука", quantity=500, unit="g")]))
    await router.handle_batch(U1, Batch(["пельмени"], []), NOW)
    dish = cooking.active_for(conn, U1)
    assert dish["name"] == "пельмени" and [i["name"] for i in cooking.ingredients(conn, dish["id"])] == ["мука"]


async def test_start_without_name_cancel(router, ai, conn):
    await run(router, ai, U1, result("cook_start"))
    reply = await router.handle_batch(U1, Batch(["отмена"], []), NOW)
    assert "ничего не начинаю" in reply.text and cooking.active_for(conn, U1) is None


async def test_model_clarification_is_remembered_for_the_next_message(router, ai, conn):
    reply = await run(router, ai, U1, result("unclear", question="Что начинаете готовить?"))
    assert reply.text == "Что начинаете готовить?"
    assert repo.get_pending(conn, U1)["kind"] == "clarify"
    await run(router, ai, U1, result("cook_start", dish_name="пельмени домашние"),
              batch=Batch(["пельмени домашние"], []))
    context = ai.calls[-1][1]
    assert "Бот ждёт ответа на вопрос: Что начинаете готовить?" in context
    assert cooking.active_for(conn, U1)["name"] == "пельмени домашние"
    assert repo.get_pending(conn, U1) is None


async def test_answer_intent_to_clarification_does_not_crash(router, ai, conn):
    await run(router, ai, U1, result("unclear", question="Что именно?"))
    reply = await run(router, ai, U1, result("answer"))
    assert "Не понял" in reply.text and repo.get_pending(conn, U1) is None


# ---------- pieces ----------

def test_standard_piece_table():
    assert standard_piece(["яйцо"], "3 крупных яйца").grams == 60
    assert standard_piece(["яйцо", "egg whole raw"], "яйца XL").grams == 69
    m = standard_piece(["яйцо"], "2 яйца")
    assert m.grams == 51 and m.size_assumed
    assert standard_piece(["мандарин", "mandarin orange raw"], "небольшой").kind == "мандарин"
    assert standard_piece(["банан"], "очень крупный банан").grams == 136  # no XL for fruit -> large
    for names in (["перепелиное яйцо"], ["баклажан", "eggplant raw"], ["апельсиновый сок"], ["пирожок"]):
        assert standard_piece(names, None) is None, names


async def test_eggs_in_pieces_use_standard_weight_marked_approximate(router, ai, conn):
    pid = seed(conn, "яйцо", 143, 12.6, 9.5, 0.7)
    reply = await run(router, ai, U1, result("log_food", [item("яйцо", quantity=3, unit="pcs")]),
                      batch=Batch(["3 крупных яйца"], []))
    e = entries(conn, U1)[0]
    assert e["amount"] == pytest.approx(180) and e["approximate"] == 1
    assert "стандартный вес" in reply.text and "крупный" in reply.text and "≈" in reply.text

    reply = await run(router, ai, U1, result("log_food", [item("яйцо", quantity=2, unit="pcs")]))
    assert entries(conn, U1)[1]["amount"] == pytest.approx(102) and "размер не указан" in reply.text
    assert products.get(conn, pid)["piece_weight_g"] is None  # shared product is not changed


async def test_stated_piece_weight_beats_standard(router, ai, conn):
    # live bug: "яйца 2 шт по 67 г каждое" was logged as 2 × 51 g
    seed(conn, "яйцо", 143, 12.6, 9.5, 0.7)
    await run(router, ai, U1, result("log_food", [item("яйцо", quantity=2, unit="pcs", piece_g=67)]))
    await run(router, ai, U1, result("log_food", [item("яйцо", quantity=2, unit="pcs")]),  # model missed it
              batch=Batch(["яйца 2 шт по 67 г каждое"], []))
    rows = entries(conn, U1)
    assert [r["amount"] for r in rows] == [pytest.approx(134), pytest.approx(134)]
    assert [r["approximate"] for r in rows] == [0, 0]  # the user's weight, not an estimate


def test_piece_weight_in_text():
    from app.portions import piece_weight_in_text as p
    assert p("яйца 2 шт по 67 г каждое") == 67 and p("2 яйца по 67г") == 67
    assert p("бананы 2 шт, 120 гр за штуку") == 120 and p("3 eggs 60 g each") == 60
    assert p("съел 2 яйца") is None and p("150 г творога") is None


async def test_eggs_as_dish_ingredient(router, ai, conn):
    seed(conn, "яйцо", 143, 12.6, 9.5, 0.7)
    await run(router, ai, U1, result("cook_start", dish_name="карбонара"))
    await run(router, ai, U1, result("cook_add", [item("яйцо", quantity=3, unit="pcs", variant="среднее")]))
    ing = cooking.ingredients(conn, cooking.active_for(conn, U1)["id"])[0]
    assert ing["amount"] == pytest.approx(153) and ing["approximate"] == 1


async def test_piece_without_standard_asks_total_weight_without_looping(router, ai, conn):
    seed(conn, "пирожок", 250, 7, 9, 35)
    reply = await run(router, ai, U1, result("log_food", [item("пирожок", quantity=2, unit="pcs")]))
    assert "Сколько весят 2 шт «пирожок» вместе" in reply.text
    reply = await run(router, ai, U1, result("answer", [item("пирожок")]))  # "не знаю"
    assert "Без веса не посчитаю" in reply.text and entries(conn, U1) == []
    await run(router, ai, U1, result("answer", [item("пирожок", quantity=150, unit="g")]))
    assert entries(conn, U1)[0]["amount"] == pytest.approx(150)  # total for both pieces


# ---------- dish card ----------

async def _finished_pasta(router, ai, conn) -> int:
    seed(conn, "курица", 110, 23, 1.5, 0)
    seed(conn, "макароны", 350, 12, 1.5, 70)
    await run(router, ai, U1, result("cook_start", [item("курица", quantity=500, unit="g")], dish_name="паста"))
    await run(router, ai, U1, result("cook_add", [item("макароны", quantity=200, unit="g")]))
    await run(router, ai, U1, result("cook_finish", final_weight=final(700)))
    await run(router, ai, U2, result("log_food", [item("паста", is_cooked_dish=True, quantity=350, unit="g")]))
    return conn.execute("SELECT id FROM dishes").fetchone()[0]


async def test_dish_card_change_weight_remove_ingredient_rename(router, ai, conn):
    did = await _finished_pasta(router, ai, conn)
    assert f"dc:{did}" in buttons(router.dishes_reply(NOW))
    card = await router.on_callback(U1, f"dc:{did}", 1, NOW)
    assert "курица 500 г" in card.text and "Осталось: 350 г" in card.text
    assert {f"dw:{did}", f"dr:{did}", f"dx:{did}"} <= set(buttons(card))

    ask = await router.on_callback(U1, f"dw:{did}", 2, NOW)
    assert "Сколько весит готовое «паста»" in ask.text
    await run(router, ai, U1, result("answer", final_weight=final(800)))
    dish = cooking.get(conn, did)
    assert dish["final_weight_g"] == 800 and dish["final_weight_kind"] == "measured"
    assert entries(conn, U2)[0]["kcal"] == pytest.approx(1250 / 800 * 350)  # portion recalculated

    pasta_id = [i["id"] for i in cooking.ingredients(conn, did) if i["name"] == "макароны"][0]
    reply = await router.on_callback(U1, f"ix:{pasta_id}", 3, NOW)
    assert "Убран «макароны»" in reply.text and "Пересчитано порций: 1" in reply.text
    assert entries(conn, U2)[0]["kcal"] == pytest.approx(550 / 800 * 350)
    assert f"ix:{pasta_id}" not in buttons(reply)

    await router.on_callback(U1, f"dr:{did}", 4, NOW)
    calls = len(ai.calls)
    reply = await router.handle_batch(U1, Batch(["  Паста   с курицей "], []), NOW)
    assert len(ai.calls) == calls  # the new name is the user's text, no AI call
    assert cooking.get(conn, did)["name"] == "Паста с курицей" and reply.action_ids
    repo.attach_bot_message(conn, reply.action_ids, 940)
    await router.on_callback(U1, "u", 940, NOW)
    assert cooking.get(conn, did)["name"] == "паста"


async def test_delete_dish_keeps_diary_portions_and_can_be_undone(router, ai, conn):
    did = await _finished_pasta(router, ai, conn)
    kcal = entries(conn, U2)[0]["kcal"]
    reply = await router.on_callback(U1, f"dx:{did}", 5, NOW)
    assert cooking.get(conn, did)["status"] == "archived" and "удалено" in reply.text
    assert f"dc:{did}" not in buttons(router.dishes_reply(NOW))
    assert entries(conn, U2)[0]["kcal"] == kcal  # snapshot kept
    stale = await router.on_callback(U1, f"dw:{did}", 6, NOW)
    assert "уже удалено" in stale.text

    repo.attach_bot_message(conn, reply.action_ids, 950)
    await router.on_callback(U1, "u", 950, NOW)
    assert cooking.get(conn, did)["status"] == "done"


async def test_delete_cooking_dish_clears_and_undo_restores_participants(router, ai, conn):
    await run(router, ai, U1, result("cook_start", dish_name="плов"))
    did = cooking.active_for(conn, U1)["id"]
    reply = await router.on_callback(U2, f"dx:{did}", 7, NOW)
    assert cooking.active_for(conn, U1) is None
    repo.attach_bot_message(conn, reply.action_ids, 960)
    await router.on_callback(U2, "u", 960, NOW)
    assert cooking.active_for(conn, U1)["id"] == did


async def test_rename_cancel_word_keeps_name(router, ai, conn):
    did = await _finished_pasta(router, ai, conn)
    await router.on_callback(U1, f"dr:{did}", 8, NOW)
    reply = await router.handle_batch(U1, Batch(["отмена"], []), NOW)
    assert "не меняю" in reply.text and cooking.get(conn, did)["name"] == "паста"
