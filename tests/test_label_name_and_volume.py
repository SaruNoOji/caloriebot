"""Live regression 2026-12-03: a canned drink from a label photo.

The product was stored as "энергетический напиток" without its brand, and the bare "500" answer to
"Сколько?" was read as grams for a per-100-ml product, so the bot asked a second time.
"""

from __future__ import annotations

from app.bot.router import Batch
from tests.conftest import NOW, U1, item, label, result, seed


def entries(conn):
    return conn.execute("SELECT * FROM diary_entries WHERE user_id = ? AND deleted_at IS NULL ORDER BY id",
                        (U1,)).fetchall()


async def send(router, ai, res, text=""):
    ai.results.append(res)
    return await router.handle_batch(U1, Batch([text] if text else [], []), NOW)


def drink(**kw):
    return item("энергетический напиток", name_en="energy drink", brand="Game Changer", **kw)


async def test_branded_drink_from_label_asks_ml_and_takes_bare_number(router, ai, conn):
    reply = await send(router, ai, result("log_food", [drink()]))  # front of the can: no values, no amount
    assert "Не нашёл КБЖУ" in reply.text

    reply = await send(router, ai, result("log_food", [drink(label=label(24, 0, 0, 6, basis="100ml"))]))
    assert "Game Changer энергетический напиток" in reply.text
    assert "в мл" in reply.text and "150 г" not in reply.text

    # The model reads a bare "500" as grams; code knows the question was about ml.
    reply = await send(router, ai, result("answer", [item("", quantity=500, unit="g")]), "500")
    assert "считается на 100 мл" not in reply.text
    (e,) = entries(conn)
    assert (e["name"], e["amount"], e["unit"]) == ("Game Changer энергетический напиток", 500, "ml")
    assert (e["kcal"], e["carbs"]) == (120, 30)


async def test_bare_number_for_a_gram_product_is_grams(router, ai, conn):
    seed(conn, "курица", 110, 23, 1.5, 0)
    await send(router, ai, result("log_food", [item("курица")]))
    await send(router, ai, result("answer", [item("")]), "200")  # the model gave no unit at all
    (e,) = entries(conn)
    assert (e["amount"], e["unit"], e["kcal"]) == (200, "g", 220)


async def test_number_with_unit_is_still_read_by_the_model(router, ai, conn):
    seed(conn, "сок", 45, 0.5, 0, 10, basis="ml")
    await send(router, ai, result("log_food", [item("сок")]))
    await send(router, ai, result("answer", [item("", quantity=0.33, unit="l")]), "0,33 л")
    (e,) = entries(conn)
    assert (e["amount"], e["unit"]) == (330, "ml")


async def test_brand_is_not_doubled_and_generic_name_still_finds_the_product(router, ai, conn):
    it = item("Cido сок", name_en="juice", brand="Cido", label=label(45, 0.5, 0, 10, basis="100ml"),
              quantity=200, unit="ml")
    await send(router, ai, result("log_food", [it]))
    assert conn.execute("SELECT name FROM products").fetchone()[0] == "Cido сок"

    await send(router, ai, result("log_food", [drink(label=label(24, 0, 0, 6, basis="100ml"), quantity=250,
                                                     unit="ml")]))
    await send(router, ai, result("log_food", [item("энергетический напиток", name_en="energy drink",
                                                    quantity=330, unit="ml")]))
    assert [e["name"] for e in entries(conn)] == ["Cido сок", "Game Changer энергетический напиток",
                                                  "Game Changer энергетический напиток"]
    assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 2
