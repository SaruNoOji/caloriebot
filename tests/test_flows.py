"""End-to-end scenarios through the Router with a fake AI and an in-memory DB."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest
import respx

from app import repo
from app.ai.schemas import Correction
from app.bot.router import Batch
from app.services import cooking, diary, products
from tests.conftest import EMPTY, NOW, U1, U2, final, item, label, result, seed


def entries(conn, uid):
    return conn.execute(
        "SELECT * FROM diary_entries WHERE user_id = ? AND deleted_at IS NULL ORDER BY id", (uid,)
    ).fetchall()


async def run(router, ai, uid, res, batch=EMPTY, now=NOW):
    ai.results.append(res)
    return await router.handle_batch(uid, batch, now)


# ---------- diary ----------

async def test_log_food_text_separate_diaries(router, ai, conn):
    seed(conn, "банан", 89, 1.1, 0.3, 22.8)
    reply = await run(router, ai, U1, result("log_food", [item("банан", quantity=130, unit="g")]))
    rows = entries(conn, U1)
    assert len(rows) == 1 and rows[0]["kcal"] == pytest.approx(115.7)
    assert entries(conn, U2) == []
    assert reply.action_ids and "116 ккал" in reply.text and "Сегодня" in reply.text


async def test_ai_context_has_no_personal_data(router, ai, conn):
    seed(conn, "банан", 89, 1.1, 0.3, 22.8)
    await run(router, ai, U1, result("log_food", [item("банан", quantity=130, unit="g")]))
    context = " ".join(ai.calls[0][1])
    assert str(U1) not in context and "A" not in context.split()


async def test_scale_display_parsed_by_code_not_model(router, ai, conn):
    seed(conn, "помидор", 18, 0.9, 0.2, 3.9)
    it = item("помидор", scale_raw="0,350 kg", quantity=999, unit="g", quantity_source="scale")
    await run(router, ai, U1, result("log_food", [it]))
    assert entries(conn, U1)[0]["amount"] == pytest.approx(350)


async def test_unitless_scale_asks_then_answer_completes(router, ai, conn):
    seed(conn, "помидор", 18, 0.9, 0.2, 3.9)
    reply = await run(router, ai, U1, result("log_food", [item("помидор", scale_raw="1.250", quantity_source="scale")]))
    assert "Сколько" in reply.text and entries(conn, U1) == []
    assert repo.get_pending(conn, U1)["kind"] == "need_quantity"
    await run(router, ai, U1, result("answer", [item("", quantity=1250, unit="g")]))
    assert entries(conn, U1)[0]["amount"] == pytest.approx(1250)
    assert repo.get_pending(conn, U1) is None


async def test_label_creates_verified_product_and_history_is_frozen(router, ai, conn):
    it = item("греческий йогурт", brand="Alma", label=label(60, 10, 0.5, 4), quantity=150, unit="g")
    await run(router, ai, U1, result("log_food", [it]))
    p = conn.execute("SELECT * FROM products").fetchone()
    assert (p["source"], p["trust"], p["kcal"]) == ("label", "verified", 60)
    assert entries(conn, U1)[0]["kcal"] == pytest.approx(90)
    # a newer label updates the shared product, old diary entry keeps its snapshot
    it2 = item("греческий йогурт", brand="Alma", label=label(80, 10, 2, 5), quantity=100, unit="g")
    reply = await run(router, ai, U2, result("log_food", [it2]))
    assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 1
    assert products.get(conn, p["id"])["kcal"] == 80
    assert entries(conn, U1)[0]["kcal"] == pytest.approx(90)
    assert entries(conn, U2)[0]["kcal"] == pytest.approx(80)
    assert "обновлено по этикетке" in reply.text


async def test_label_per_serving_in_ml(router, ai, conn):
    lab = label(100, 2, 1, 15, basis="serving", serving_size=250, serving_unit="ml")
    await run(router, ai, U1, result("log_food", [item("кефир", brand="Rīga", label=lab, quantity=500, unit="ml")]))
    p = conn.execute("SELECT * FROM products").fetchone()
    assert p["basis"] == "ml" and p["kcal"] == pytest.approx(40)
    assert entries(conn, U1)[0]["kcal"] == pytest.approx(200)


async def test_implausible_label_is_rejected(router, ai, conn):
    reply = await run(router, ai, U1, result("log_food", [item("x", brand="Y", label=label(500, 80, 60, 40), quantity=10, unit="g")]))
    assert "проверку" in reply.text
    assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0


async def test_ml_without_density_asks_for_grams(router, ai, conn):
    seed(conn, "мёд", 304, 0.3, 0, 82.4)
    reply = await run(router, ai, U1, result("log_food", [item("мёд", quantity=20, unit="ml")]))
    assert "граммах" in reply.text and entries(conn, U1) == []


async def test_day_boundary_per_user(router, ai, conn):
    seed(conn, "банан", 89, 1.1, 0.3, 22.8)
    night = datetime(2026, 11, 28, 0, 30, tzinfo=timezone.utc)  # 02:30 Riga on Nov 28
    await run(router, ai, U1, result("log_food", [item("банан", quantity=100, unit="g")]), now=night)
    await run(router, ai, U2, result("log_food", [item("банан", quantity=100, unit="g")]), now=night)
    assert entries(conn, U1)[0]["local_date"] == "2026-11-27"  # day starts at 05:00
    assert entries(conn, U2)[0]["local_date"] == "2026-11-28"  # day starts at 02:00


async def test_yesterday_offset(router, ai, conn):
    seed(conn, "банан", 89, 1.1, 0.3, 22.8)
    await run(router, ai, U1, result("log_food", [item("банан", quantity=100, unit="g")], day_offset=-1))
    assert entries(conn, U1)[0]["local_date"] == "2026-11-26"


# ---------- cooking ----------

def _seed_pasta(conn):
    seed(conn, "куриная грудка", 120, 22.5, 2.6, 0, state="raw")
    seed(conn, "макароны", 371, 13, 1.5, 75, state="raw")
    seed(conn, "сливки", 200, 2.5, 20, 3, basis="ml", density_g_per_ml=1.01, source="label", trust="verified")
    seed(conn, "масло", 884, 0, 100, 0)


async def test_cooking_together_portions_and_forgotten_ingredient(router, ai, conn):
    _seed_pasta(conn)
    await run(router, ai, U1, result("cook_start", [item("куриная грудка", state="raw", quantity=500, unit="g")],
                                     dish_name="паста с курицей"))
    dish = cooking.active_for(conn, U1)
    reply = await run(router, ai, U2, result("cook_start", dish_name="паста"))
    assert "Присоединился" in reply.text and cooking.active_for(conn, U2)["id"] == dish["id"]
    await run(router, ai, U2, result("cook_add", [item("макароны", state="raw", quantity=300, unit="g"),
                                                  item("сливки", quantity=200, unit="ml")]))
    await run(router, ai, U1, result("cook_add", [item("масло", quantity=15, unit="g")]))
    assert len(cooking.ingredients(conn, dish["id"])) == 4

    reply = await run(router, ai, U1, result("cook_finish", final_weight=final(1450)))
    done = cooking.get(conn, dish["id"])
    assert done["status"] == "done" and done["final_weight_kind"] == "measured"
    assert done["total_kcal"] == pytest.approx(2245.6)
    assert done["raw_weight_g"] == pytest.approx(1017)
    assert cooking.per100_of_dish(done).kcal == pytest.approx(2245.6 / 14.5)
    assert cooking.active_for(conn, U1) is None and cooking.active_for(conn, U2) is None
    assert "На 100 г" in reply.text

    await run(router, ai, U1, result("log_food", [item("паста", is_cooked_dish=True, quantity=350, unit="g")]))
    await run(router, ai, U2, result("log_food", [item("паста", is_cooked_dish=True, quantity=300, unit="g")]))
    assert entries(conn, U1)[0]["kcal"] == pytest.approx(2245.6 / 1450 * 350)
    assert cooking.remaining(conn, cooking.get(conn, dish["id"])) == pytest.approx(800)

    # "я забыл добавить 10 г масла" after finishing -> dish and both portions recalculated
    reply = await run(router, ai, U1, result("cook_add", [item("масло", quantity=10, unit="g")]))
    assert "пересчитано" in reply.text
    new_total = 2245.6 + 88.4
    assert entries(conn, U1)[0]["kcal"] == pytest.approx(new_total / 1450 * 350)
    assert entries(conn, U2)[0]["kcal"] == pytest.approx(new_total / 1450 * 300)


async def test_finish_without_weight_asks_then_measured(router, ai, conn):
    _seed_pasta(conn)
    await run(router, ai, U1, result("cook_start", [item("масло", quantity=15, unit="g")], dish_name="соус"))
    reply = await run(router, ai, U1, result("cook_finish"))
    assert "Сколько весит" in reply.text and reply.buttons
    await run(router, ai, U1, result("answer", final_weight=final(1000, tare=600)))
    dish = conn.execute("SELECT * FROM dishes").fetchone()
    assert dish["status"] == "done" and dish["final_weight_g"] == pytest.approx(400)


async def test_finish_unknown_weight_is_estimated_and_marked(router, ai, conn):
    _seed_pasta(conn)
    await run(router, ai, U1, result("cook_start", [item("куриная грудка", state="raw", quantity=500, unit="g")],
                                     dish_name="курица"))
    reply = await run(router, ai, U1, result("cook_finish", final_weight=final(unknown=True)))
    dish = conn.execute("SELECT * FROM dishes").fetchone()
    assert dish["final_weight_kind"] == "estimated" and dish["final_weight_g"] == pytest.approx(500)
    assert "не измерен" in reply.text
    await run(router, ai, U1, result("log_food", [item("курица", is_cooked_dish=True, quantity=200, unit="g")]))
    assert entries(conn, U1)[0]["approximate"] == 1


async def test_cook_add_without_dish_offers_diary(router, ai, conn):
    seed(conn, "масло", 884, 0, 100, 0)
    reply = await run(router, ai, U1, result("cook_add", [item("масло", quantity=10, unit="g")]))
    assert "ничего не готовится" in reply.text
    assert [d for row in reply.buttons for _, d in row if d.startswith("cd:")]  # food is not dropped
    assert entries(conn, U1) == []


async def test_portion_choice_between_dishes(router, ai, conn):
    oil = products.get(conn, seed(conn, "масло", 884, 0, 100, 0))
    ids = []
    for name in ("суп грибной", "суп куриный"):
        did, _ = cooking.start(conn, U1, name, NOW)
        cooking.add_ingredient(conn, did, oil, 10, "g", U1, NOW)
        cooking.finish(conn, did, U1, 500, NOW)
        ids.append(did)
    reply = await run(router, ai, U1, result("log_food", [item("суп", is_cooked_dish=True, quantity=250, unit="g")]))
    assert len(reply.buttons) == 2
    reply = await router.on_callback(U1, f"pd:{ids[1]}", 999, NOW)
    row = entries(conn, U1)[0]
    assert row["dish_id"] == ids[1] and row["amount"] == 250


async def test_loss_row_reduces_dish(router, ai, conn):
    _seed_pasta(conn)
    await run(router, ai, U1, result("cook_start", [item("масло", quantity=20, unit="g")], dish_name="жарка"))
    await run(router, ai, U1, result("cook_add", [item("масло", quantity=5, unit="g", is_loss=True)]))
    total, raw = cooking.totals(conn, cooking.active_for(conn, U1)["id"])
    assert total.kcal == pytest.approx(884 * 0.15) and raw == pytest.approx(15)


# ---------- corrections & undo ----------

def _corr(**kw):
    base = dict(target="last", target_name=None, new_quantity=None, new_unit=None, new_scale_raw=None, new_product=None)
    base.update(kw)
    return Correction(**base)


async def test_correct_last_amount_and_product(router, ai, conn):
    seed(conn, "курица", 165, 31, 3.6, 0)
    seed(conn, "индейка", 135, 29, 1.7, 0)
    await run(router, ai, U1, result("log_food", [item("курица", quantity=150, unit="g")]))
    await run(router, ai, U1, result("correct", correction=_corr(new_quantity=180, new_unit="g")))
    row = entries(conn, U1)[0]
    assert row["amount"] == 180 and row["kcal"] == pytest.approx(165 * 1.8)
    await run(router, ai, U1, result("correct", correction=_corr(new_product=item("индейка"))))
    row = entries(conn, U1)[0]
    assert row["name"] == "индейка" and row["kcal"] == pytest.approx(135 * 1.8)


async def test_correction_by_reply_targets_that_entry(router, ai, conn):
    seed(conn, "банан", 89, 1.1, 0.3, 22.8)
    seed(conn, "яблоко", 52, 0.3, 0.2, 14)
    first = await run(router, ai, U1, result("log_food", [item("банан", quantity=100, unit="g")]))
    repo.attach_bot_message(conn, first.action_ids, 501)
    await run(router, ai, U1, result("log_food", [item("яблоко", quantity=100, unit="g")]))
    await run(router, ai, U1, result("correct", correction=_corr(target="replied", new_quantity=150, new_unit="g")),
              batch=Batch(["не 100, а 150"], [], None, 501))
    banana, apple = entries(conn, U1)
    assert banana["amount"] == 150 and apple["amount"] == 100


async def test_undo_button_reverts_whole_reply(router, ai, conn):
    seed(conn, "банан", 89, 1.1, 0.3, 22.8)
    reply = await run(router, ai, U1, result("log_food", [item("банан", quantity=100, unit="g")]))
    repo.attach_bot_message(conn, reply.action_ids, 700)
    undo = await router.on_callback(U1, "u", 700, NOW)
    assert "Отменено" in undo.text and entries(conn, U1) == []
    again = await router.on_callback(U1, "u", 700, NOW)
    assert "Уже отменено" in again.text or "Нечего" in again.text


async def test_undo_finish_blocked_when_portions_exist(router, ai, conn):
    oil = products.get(conn, seed(conn, "масло", 884, 0, 100, 0))
    did, _ = cooking.start(conn, U1, "соус", NOW)
    cooking.add_ingredient(conn, did, oil, 10, "g", U1, NOW)
    cooking.finish(conn, did, U1, 100, NOW)
    diary.add_dish_portion(conn, repo.get_user(conn, U2), cooking.get(conn, did), 50, NOW, "Europe/Riga")
    reply = await run(router, ai, U1, result("undo"))
    assert "Не могу отменить" in reply.text
    assert cooking.get(conn, did)["status"] == "done"


async def test_delete_last_ingredient(router, ai, conn):
    _seed_pasta(conn)
    await run(router, ai, U1, result("cook_start", [item("масло", quantity=10, unit="g")], dish_name="омлет"))
    await run(router, ai, U1, result("cook_add", [item("сливки", quantity=50, unit="ml")]))
    await run(router, ai, U1, result("delete", correction=_corr()))
    dish = cooking.active_for(conn, U1)
    assert [r["name"] for r in cooking.ingredients(conn, dish["id"])] == ["масло"]


# ---------- lookup paths ----------

@respx.mock
async def test_generic_food_from_usda_model_only_picks(router, ai, conn):
    respx.get("https://api.nal.usda.gov/fdc/v1/foods/search").mock(return_value=httpx.Response(200, json={
        "foods": [{"fdcId": 1105314, "description": "Bananas, ripe and slightly ripe, raw", "dataType": "Foundation",
                   "foodNutrients": [
                       {"nutrientNumber": "208", "nutrientName": "Energy", "unitName": "KCAL", "value": 97},
                       {"nutrientNumber": "203", "nutrientName": "Protein", "unitName": "G", "value": 0.74},
                       {"nutrientNumber": "204", "nutrientName": "Total lipid (fat)", "unitName": "G", "value": 0.29},
                       {"nutrientNumber": "205", "nutrientName": "Carbohydrate, by difference", "unitName": "G", "value": 23}]}]}))
    ai.usda_choice = 1105314
    reply = await run(router, ai, U1, result("log_food", [item("банан", name_en="banana", quantity=100, unit="g")]))
    p = conn.execute("SELECT * FROM products").fetchone()
    assert (p["source"], p["source_ref"], p["kcal"]) == ("usda", "1105314", 97)
    assert "USDA" in reply.text
    # second time: from the shared base, no new lookup
    await run(router, ai, U2, result("log_food", [item("банан", name_en="banana", quantity=50, unit="g")]))
    assert [c[0] for c in ai.calls].count("choose_usda") == 1


@respx.mock
async def test_usda_invalid_choice_is_rejected(router, ai, conn):
    respx.get("https://api.nal.usda.gov/fdc/v1/foods/search").mock(return_value=httpx.Response(200, json={"foods": []}))
    reply = await run(router, ai, U1, result("log_food", [item("банан", name_en="banana", quantity=100, unit="g")]))
    assert "Не нашёл КБЖУ" in reply.text and reply.buttons[0][0][1].startswith("est:")


async def test_branded_not_found_then_explicit_estimate(router, ai, conn):
    reply = await run(router, ai, U1, result("log_food", [item("шоколад", brand="Laima", quantity=50, unit="g")]))
    assert "этикетки" in reply.text and entries(conn, U1) == []
    stale = await router.on_callback(U1, "est:deadbeef", 900, NOW)
    assert "неактуален" in stale.text and entries(conn, U1) == []
    token = repo.get_pending(conn, U1)["token"]
    reply = await router.on_callback(U1, f"est:{token}", 900, NOW)
    p = conn.execute("SELECT * FROM products").fetchone()
    assert (p["source"], p["trust"]) == ("estimate", "approximate")
    row = entries(conn, U1)[0]
    assert row["approximate"] == 1 and row["kcal"] == pytest.approx(125)
    assert "≈" in reply.text


async def test_branded_not_found_then_label_photo(router, ai, conn):
    await run(router, ai, U1, result("log_food", [item("шоколад", brand="Laima", quantity=50, unit="g")]))
    await run(router, ai, U1, result("log_food", [item("шоколад", brand="Laima", label=label(540, 7, 32, 55))]))
    row = entries(conn, U1)[0]
    assert row["amount"] == 50 and row["kcal"] == pytest.approx(270) and row["approximate"] == 0


# ---------- misc ----------

async def test_goals_and_today_summary(router, ai, conn):
    seed(conn, "банан", 89, 1.1, 0.3, 22.8)
    await run(router, ai, U1, result("set_goals", goals={"kcal": 2000, "protein": 130, "fat": None, "carbs": None}))
    reply = await run(router, ai, U1, result("log_food", [item("банан", quantity=100, unit="g")]))
    assert "89 / 2000 ккал" in reply.text
    async with router.lock:
        today = router.today_reply(repo.get_user(conn, U1), NOW, 0)
    assert "банан" in today.text


async def test_duplicate_warning(router, ai, conn):
    seed(conn, "банан", 89, 1.1, 0.3, 22.8)
    await run(router, ai, U1, result("log_food", [item("банан", quantity=100, unit="g")]))
    reply = await run(router, ai, U1, result("log_food", [item("банан", quantity=100, unit="g")]),
                      now=NOW + timedelta(minutes=1))
    assert "повтор" in reply.text


def test_inbox_dedupe(conn):
    kw = dict(chat_id=1, message_id=10, user_id=U1, media_group_id=None, text="x", photo_file_ids=[],
              reply_to_message_id=None)
    assert repo.insert_inbox(conn, **kw) is True
    assert repo.insert_inbox(conn, **kw) is False


# ---------- regressions from code review ----------

async def test_same_barcode_label_after_undo_does_not_crash(router, ai, conn):
    it = item("сок", brand="Cido", barcode="4750000000000", label=label(45, 0.5, 0, 10, basis="100ml"),
              quantity=200, unit="ml")
    reply = await run(router, ai, U1, result("log_food", [it]))
    repo.attach_bot_message(conn, reply.action_ids, 801)
    conn.execute("UPDATE products SET archived = 1")  # e.g. product creation undone
    reply = await run(router, ai, U1, result("log_food", [it]))
    assert "⚠️ Не получилось" not in reply.text
    assert conn.execute("SELECT COUNT(*) FROM products WHERE archived = 0").fetchone()[0] == 1


@respx.mock
async def test_model_barcode_with_bad_check_digit_is_ignored(router, ai, conn):
    # Eval regression: the model read 4752050999846 as 475205099846 (one digit lost).
    off = respx.get(url__startswith="https://world.openfoodfacts.org/").mock(return_value=httpx.Response(404))
    seed(conn, "куриное филе", 110, 23, 1.5, 0, brand="Rimi")
    bad = item("куриное филе", brand="Rimi", barcode="475205099846", quantity=200, unit="g")
    await run(router, ai, U1, result("log_food", [bad]))
    assert off.call_count == 0  # no lookup by a wrong code
    assert [e["name"] for e in entries(conn, U1)] == ["куриное филе"]  # found by name instead
    assert conn.execute("SELECT barcode FROM products").fetchone()[0] is None  # wrong code not stored

    good = item("кефир", brand="Rimi", barcode="4752050 999846", quantity=200, unit="g")  # spaces as printed
    await run(router, ai, U1, result("log_food", [good]))
    assert off.call_count == 1 and off.calls[0].request.url.path.endswith("/4752050999846.json")


def test_gtin_check_digit():
    from app.lookup.resolver import gtin_ok
    for code in ("4752050999846", "4750072131367", "8801043150620", "5000112637922", "96385074", "036000291452"):
        assert gtin_ok(code), code
    for code in ("475205099846", "4752050999847", "1234567", "abcdefgh", "4752050999846000"):
        assert not gtin_ok(code), code


async def test_orphan_product_create_not_undone_as_last(router, ai, conn):
    seed(conn, "банан", 89, 1.1, 0.3, 22.8)
    reply = await run(router, ai, U1, result("log_food", [item("банан", quantity=100, unit="g")]))
    repo.attach_bot_message(conn, reply.action_ids, 802)
    # label creates a product, then the bot asks for weight (no answer ever comes)
    await run(router, ai, U1, result("log_food", [item("йогурт", brand="Alma", label=label(60, 10, 0.5, 4))]))
    await run(router, ai, U1, result("undo"))  # must undo the banana, not archive the yogurt
    assert entries(conn, U1) == []
    assert conn.execute("SELECT archived FROM products WHERE name = 'Alma йогурт'").fetchone()[0] == 0


async def test_portion_correction_in_kg(router, ai, conn):
    oil = products.get(conn, seed(conn, "масло", 884, 0, 100, 0))
    did, _ = cooking.start(conn, U1, "паста", NOW)
    cooking.add_ingredient(conn, did, oil, 100, "g", U1, NOW)
    cooking.finish(conn, did, U1, 2000, NOW)
    await run(router, ai, U1, result("log_food", [item("паста", is_cooked_dish=True, quantity=350, unit="g")]))
    await run(router, ai, U1, result("correct", correction=_corr(new_quantity=0.4, new_unit="kg")))
    assert entries(conn, U1)[0]["amount"] == pytest.approx(400)


async def test_reply_with_several_items_needs_name(router, ai, conn):
    seed(conn, "банан", 89, 1.1, 0.3, 22.8)
    seed(conn, "яблоко", 52, 0.3, 0.2, 14)
    reply = await run(router, ai, U1, result("log_food", [item("банан", quantity=100, unit="g"),
                                                          item("яблоко", quantity=100, unit="g")]))
    repo.attach_bot_message(conn, reply.action_ids, 803)
    batch = Batch(["не 100, а 150"], [], None, 803)
    unclear = await run(router, ai, U1, result("correct", correction=_corr(target="replied", new_quantity=150,
                                                                        new_unit="g")), batch=batch)
    assert "назови" in unclear.text
    await run(router, ai, U1, result("correct", correction=_corr(target="replied", target_name="банан",
                                                              new_quantity=150, new_unit="g")), batch=batch)
    banana, apple = entries(conn, U1)
    assert banana["amount"] == 150 and apple["amount"] == 100


async def test_stale_dish_button_ignored(router, ai, conn):
    oil = products.get(conn, seed(conn, "масло", 884, 0, 100, 0))
    did, _ = cooking.start(conn, U1, "суп", NOW)
    cooking.add_ingredient(conn, did, oil, 10, "g", U1, NOW)
    cooking.finish(conn, did, U1, 500, NOW)
    reply = await router.on_callback(U1, f"pd:{did}", 1, NOW)
    assert "неактуален" in reply.text and entries(conn, U1) == []


async def test_measured_weight_clears_approximate_portions(router, ai, conn):
    oil = products.get(conn, seed(conn, "масло", 884, 0, 100, 0))
    did, _ = cooking.start(conn, U1, "соус", NOW)
    cooking.add_ingredient(conn, did, oil, 100, "g", U1, NOW)
    cooking.finish(conn, did, U1, None, NOW)
    diary.add_dish_portion(conn, repo.get_user(conn, U1), cooking.get(conn, did), 50, NOW, "Europe/Riga")
    assert entries(conn, U1)[0]["approximate"] == 1
    cooking.set_final_weight(conn, did, 80, U1)
    row = entries(conn, U1)[0]
    assert row["approximate"] == 0 and row["kcal"] == pytest.approx(884 / 80 * 50)


async def test_undo_last_via_command_is_transactional(router, ai, conn):
    seed(conn, "банан", 89, 1.1, 0.3, 22.8)
    await run(router, ai, U1, result("log_food", [item("банан", quantity=100, unit="g")]))
    reply = await router.command(U1, lambda u: router.undo_last(u, NOW))
    assert "Отменено" in reply.text and entries(conn, U1) == []


async def test_old_pending_question_expires(router, ai, conn):
    seed(conn, "помидор", 18, 0.9, 0.2, 3.9)
    await run(router, ai, U1, result("log_food", [item("помидор")]))
    p = repo.get_pending(conn, U1)
    p["created_at"] = "2026-11-26T00:00:00+00:00"
    repo.set_pending(conn, U1, p)
    reply = await run(router, ai, U1, result("answer", [item("", quantity=200, unit="g")]))
    assert entries(conn, U1) == [] and "Не понял" in reply.text


async def test_inbox_marked_done_in_same_transaction(router, ai, conn):
    seed(conn, "банан", 89, 1.1, 0.3, 22.8)
    repo.insert_inbox(conn, chat_id=1, message_id=5, user_id=U1, media_group_id=None, text="банан 100",
                      photo_file_ids=[], reply_to_message_id=None)
    inbox_id = conn.execute("SELECT id FROM inbox").fetchone()[0]
    await run(router, ai, U1, result("log_food", [item("банан", quantity=100, unit="g")]),
              batch=Batch(["банан 100"], [], inbox_ids=[inbox_id]))
    assert conn.execute("SELECT status FROM inbox").fetchone()[0] == "done"
