"""«🔁 Приготовить снова»: a new dish with the ingredients and weights of a finished one (PROJECT §3.3a)."""

from __future__ import annotations

import pytest

from app import repo
from app.ai.schemas import Correction
from app.bot.router import edit_row
from app.services import cooking
from tests.conftest import EMPTY, NOW, U1, U2, final, item, result, seed


async def run(router, ai, uid, res):
    ai.results.append(res)
    return await router.handle_batch(uid, EMPTY, NOW)


def buttons(reply, markup=False):
    rows = reply.edit_markup if markup else reply.buttons
    return [data for row in rows for _, data in row]


async def finished_croutons(router, ai, conn) -> int:
    seed(conn, "хлеб", 250, 8, 3, 48)
    seed(conn, "масло оливковое", 900, 0, 100, 0)
    await run(router, ai, U1, result("cook_start", [item("хлеб", quantity=200, unit="g")],
                                     dish_name="чесночные сухарики"))
    await run(router, ai, U1, result("cook_add", [item("масло оливковое", quantity=20, unit="g")]))
    await run(router, ai, U1, result("cook_add", [item("масло оливковое", quantity=5, unit="g", is_loss=True)]))
    await run(router, ai, U1, result("cook_finish", final_weight=final(180)))
    return conn.execute("SELECT id FROM dishes").fetchone()[0]


def ingredients(conn, did):
    return [(i["name"], i["amount"]) for i in cooking.ingredients(conn, did)]


async def test_cook_again_copies_ingredients_with_current_values(router, ai, conn):
    old = await finished_croutons(router, ai, conn)
    card = await router.on_callback(U1, f"dc:{old}", 1, NOW)
    assert f"dn:{old}" in buttons(card)

    conn.execute("UPDATE products SET kcal = 260 WHERE name = 'хлеб'")  # e.g. fixed from a label since
    reply = await router.on_callback(U1, f"dn:{old}", 2, NOW)
    new = cooking.active_for(conn, U1)
    assert new is not None and new["id"] != old and new["name"] == "чесночные сухарики"
    assert ingredients(conn, new["id"]) == [("хлеб", 200), ("масло оливковое", 20)]  # the loss is not copied
    assert cooking.ingredients(conn, new["id"])[0]["kcal"] == pytest.approx(520)
    assert "как в прошлый раз" in reply.text and "хлеб 200 г" in reply.text
    assert reply.editable and len(reply.action_ids) == 3  # dish_start + 2 ingredients

    assert cooking.get(conn, old)["status"] == "done"  # the old dish is untouched
    assert ingredients(conn, old) == [("хлеб", 200), ("масло оливковое", 20), ("масло оливковое", -5)]


async def test_weights_are_corrected_via_edit_then_finished(router, ai, conn):
    old = await finished_croutons(router, ai, conn)
    reply = await router.on_callback(U1, f"dn:{old}", 2, NOW)
    repo.attach_bot_message(conn, reply.action_ids, 60)
    menu = await router.on_callback(U1, "ed", 60, NOW)
    bread = [d for d in buttons(menu, markup=True) if d.startswith("ee:")][0]
    await router.on_callback(U1, "em:" + bread[3:], 60, NOW)
    fix = Correction(target="last", target_name=None, new_quantity=250, new_unit="g", new_scale_raw=None,
                     new_product=None)
    await run(router, ai, U1, result("correct", correction=fix))
    new = cooking.active_for(conn, U1)["id"]
    assert ingredients(conn, new) == [("хлеб", 250), ("масло оливковое", 20)]

    await run(router, ai, U1, result("cook_finish", final_weight=final(210)))
    assert cooking.get(conn, new)["status"] == "done"


async def test_cancel_removes_the_whole_new_dish(router, ai, conn):
    old = await finished_croutons(router, ai, conn)
    reply = await router.on_callback(U1, f"dn:{old}", 2, NOW)
    assert reply.editable and edit_row()  # «✏️ Изменить» + «↩️ Отменить»
    repo.attach_bot_message(conn, reply.action_ids, 61)
    await router.on_callback(U1, "u", 61, NOW)
    assert cooking.active_for(conn, U1) is None
    assert conn.execute("SELECT COUNT(*) FROM dishes WHERE status != 'archived'").fetchone()[0] == 1


async def test_refused_while_cooking_or_for_unfinished_dish(router, ai, conn):
    old = await finished_croutons(router, ai, conn)
    await run(router, ai, U1, result("cook_start", dish_name="суп"))
    soup = cooking.active_for(conn, U1)["id"]
    reply = await router.on_callback(U1, f"dn:{old}", 3, NOW)
    assert "Ты уже готовишь «суп»" in reply.text
    assert conn.execute("SELECT COUNT(*) FROM dishes").fetchone()[0] == 2

    card = await router.on_callback(U1, f"dc:{soup}", 4, NOW)
    assert f"dn:{soup}" not in buttons(card)
    reply = await router.on_callback(U2, f"dn:{soup}", 5, NOW)
    assert "только готовое" in reply.text
