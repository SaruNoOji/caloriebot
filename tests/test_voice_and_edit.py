"""Voice messages, several items at once with questions in turn, "✏️ Изменить" per item (PROJECT §3.1, §3.1a)."""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
import respx

from app import repo
from app.ai import client as client_mod
from app.ai.client import AIClient, AIError, BudgetExceeded
from app.ai.schemas import Correction
from app.bot import handlers
from app.bot.router import Batch, edit_row
from app.services import cooking
from tests.conftest import NOW, U1, U2, item, result, seed

VOICE = "курица 500 грамм, ананас консервированный 100 грамм, сметана 15% 100 грамм"


def entries(conn, uid):
    return conn.execute(
        "SELECT * FROM diary_entries WHERE user_id = ? AND deleted_at IS NULL ORDER BY id", (uid,)
    ).fetchall()


def three_items(**kw):
    return [item("курица", quantity=kw.get("chicken", 500), unit="g"),
            item("ананас консервированный", quantity=kw.get("pineapple", 100), unit="g"),
            item("сметана", variant="15%", quantity=kw.get("cream", 100), unit="g")]


def seed_three(conn):
    seed(conn, "курица", 110, 23, 1.5, 0)
    seed(conn, "ананас консервированный", 60, 0.4, 0.1, 15)
    seed(conn, "сметана", 160, 2.5, 15, 3.5)


def data(rows):
    return [d for row in rows for _, d in row]


def fix(qty=None, unit="g", product=None):
    return Correction(target="last", target_name=None, new_quantity=qty, new_unit=unit if qty else None,
                      new_scale_raw=None, new_product=product)


async def say(router, ai, res, text=VOICE, uid=U1):
    """A voice message: transcript queued in the fake AI, then the extraction result."""
    ai.transcripts.append(text)
    ai.results.append(res)
    return await router.handle_batch(uid, Batch([], [], voices=[(b"OggS...", 6.0)]), NOW)


async def write(router, ai, res, text="", uid=U1):
    ai.results.append(res)
    return await router.handle_batch(uid, Batch([text] if text else [], []), NOW)


async def voice_logged(router, ai, conn, message_id=700):
    seed_three(conn)
    reply = await say(router, ai, result("log_food", three_items()))
    repo.attach_bot_message(conn, reply.action_ids, message_id)
    return reply


# ---------- voice ----------

async def test_voice_logs_all_items_and_shows_what_was_heard(router, ai, conn):
    reply = await voice_logged(router, ai, conn)
    assert [e["name"] for e in entries(conn, U1)] == ["курица", "ананас консервированный", "сметана"]
    assert reply.text.startswith(f"🎤 Расслышал: «{VOICE}»")
    assert "курица 500 г" in reply.text and "сметана 100 г" in reply.text
    assert reply.text.endswith("Всё верно?") and reply.editable
    # the transcript is the user's text for the model, marked as a voice transcript
    context = next(c for name, c in ai.calls if name == "extract")
    assert any("расшифровка голосового" in line for line in context)
    assert ai.calls[0] == ("transcribe", (b"OggS...", 6.0))


async def test_voice_single_item_is_editable_too(router, ai, conn):
    seed(conn, "банан", 89, 1.1, 0.3, 22.8)
    reply = await say(router, ai, result("log_food", [item("банан", quantity=130, unit="g")]), "банан 130 грамм")
    assert reply.editable and "Всё верно?" in reply.text


async def test_text_with_several_items_is_editable_without_voice_header(router, ai, conn):
    seed_three(conn)
    reply = await write(router, ai, result("log_food", three_items()), "курица 500, ананас 100, сметана 100")
    assert reply.editable and "🎤" not in reply.text and "Всё верно?" not in reply.text
    seed(conn, "банан", 89, 1.1, 0.3, 22.8)
    one = await write(router, ai, result("log_food", [item("банан", quantity=130, unit="g")]), "банан 130")
    assert not one.editable and one.undoable


async def test_voice_not_heard_or_ai_error(router, ai, conn):
    ai.transcripts.append("")
    reply = await router.handle_batch(U1, Batch([], [], voices=[(b"x", 1.0)]), NOW)
    assert "Не расслышал" in reply.text and not any(n == "extract" for n, _ in ai.calls)
    ai.transcripts.append(BudgetExceeded("limit"))
    reply = await router.handle_batch(U1, Batch([], [], voices=[(b"x", 1.0)]), NOW)
    assert "лимит" in reply.text
    ai.transcripts.append(AIError("AI HTTP 500", 500))
    reply = await router.handle_batch(U1, Batch([], [], voices=[(b"x", 1.0)]), NOW)
    assert "ошибка AI-сервиса" in reply.text
    # live 2026-12-02: the project key may use only the chat model -> 403 on transcription
    ai.transcripts.append(AIError("AI HTTP 403 (model_not_found)", 403))
    reply = await router.handle_batch(U1, Batch([], [], voices=[(b"x", 1.0)]), NOW)
    assert "нет доступа к модели расшифровки (gpt-transcribe)" in reply.text


async def test_voice_answers_dish_name_question_without_extraction(router, ai, conn):
    await write(router, ai, result("cook_start"), "начинаю готовить")
    ai.transcripts.append("пельмени домашние")
    reply = await router.handle_batch(U1, Batch([], [], voices=[(b"x", 2.0)]), NOW)
    assert cooking.active_for(conn, U1)["name"] == "пельмени домашние"
    assert "Расслышал" in reply.text and [n for n, _ in ai.calls].count("extract") == 1


async def test_cancel_undoes_everything_from_the_voice_message(router, ai, conn):
    await voice_logged(router, ai, conn)
    await router.on_callback(U1, "u", 700, NOW)
    assert entries(conn, U1) == []


# ---------- "✏️ Изменить" ----------

async def test_edit_menu_lists_items_and_goes_back(router, ai, conn):
    await voice_logged(router, ai, conn)
    menu = await router.on_callback(U1, "ed", 700, NOW)
    assert menu.text == "" and menu.edit_markup[-1] == [("← Назад", "eb")]
    labels = [t for row in menu.edit_markup[:-1] for t, _ in row]
    assert labels == ["✏️ курица 500 г", "✏️ ананас консервированный 100 г", "✏️ сметана 100 г"]
    item_menu = await router.on_callback(U1, data(menu.edit_markup)[0], 700, NOW)
    assert data(item_menu.edit_markup)[:2] == [d.replace("ee:", "em:") for d in data(menu.edit_markup)[:1]] + [
        data(menu.edit_markup)[0].replace("ee:", "er:")]
    back = await router.on_callback(U1, "eb", 700, NOW)
    assert back.edit_markup == [edit_row()]


async def test_delete_one_item_keeps_the_others(router, ai, conn):
    await voice_logged(router, ai, conn)
    menu = await router.on_callback(U1, "ed", 700, NOW)
    pineapple = data(menu.edit_markup)[1].split(":")[1]
    reply = await router.on_callback(U1, f"er:{pineapple}", 700, NOW)
    assert "Удалено из дневника: ананас консервированный" in reply.text and reply.undoable
    assert reply.edit_markup == [edit_row()]  # the voice message keyboard is back to "Изменить / Отменить"
    assert [e["name"] for e in entries(conn, U1)] == ["курица", "сметана"]
    again = await router.on_callback(U1, f"er:{pineapple}", 700, NOW)
    assert "уже удалена" in again.text and len(entries(conn, U1)) == 2
    menu = await router.on_callback(U1, "ed", 700, NOW)
    assert len(menu.edit_markup) == 3  # 2 items + back
    repo.attach_bot_message(conn, reply.action_ids, 701)
    await router.on_callback(U1, "u", 701, NOW)  # undo the delete
    assert len(entries(conn, U1)) == 3


async def edit_chicken(router, ai, conn):
    await voice_logged(router, ai, conn)
    menu = await router.on_callback(U1, "ed", 700, NOW)
    chicken = data(menu.edit_markup)[0].split(":")[1]
    ask = await router.on_callback(U1, f"em:{chicken}", 700, NOW)
    assert "Как правильно вместо «курица 500 г»?" in ask.text
    assert repo.get_pending(conn, U1)["kind"] == "edit_entry"
    return chicken


async def test_edit_weight_only(router, ai, conn):
    await edit_chicken(router, ai, conn)
    reply = await write(router, ai, result("correct", correction=fix(450)), "450 г")
    rows = entries(conn, U1)
    assert [(e["name"], e["amount"]) for e in rows] == [("курица", 450), ("ананас консервированный", 100),
                                                         ("сметана", 100)]
    assert "курица 450 г" in reply.text and repo.get_pending(conn, U1) is None
    context = [c for n, c in ai.calls if n == "extract"][-1]
    assert any("исправляет одну запись: курица 500 г" in line for line in context)


async def test_edit_by_voice_with_an_item_instead_of_a_correction(router, ai, conn):
    await edit_chicken(router, ai, conn)
    await say(router, ai, result("log_food", [item("курица", quantity=450, unit="g")]), "курица 450 грамм")
    assert [(e["name"], e["amount"]) for e in entries(conn, U1)][0] == ("курица", 450)
    assert len(entries(conn, U1)) == 3


async def test_edit_product_keeps_the_weight(router, ai, conn):
    seed(conn, "индейка", 104, 21, 2, 0)
    await edit_chicken(router, ai, conn)
    await write(router, ai, result("log_food", [item("индейка")]), "индейка")
    assert [(e["name"], e["amount"]) for e in entries(conn, U1)][0] == ("индейка", 500)


async def test_edit_says_delete(router, ai, conn):
    await edit_chicken(router, ai, conn)
    await write(router, ai, result("delete", correction=fix()), "удали")
    assert [e["name"] for e in entries(conn, U1)] == ["ананас консервированный", "сметана"]


async def test_edit_replaced_by_several_items(router, ai, conn):
    seed(conn, "рис", 360, 7, 0.6, 79)
    await edit_chicken(router, ai, conn)
    reply = await write(router, ai, result("log_food", [item("курица", quantity=300, unit="g"),
                                                        item("рис", quantity=200, unit="g")]),
                        "курица 300 и рис 200")
    assert [(e["name"], e["amount"]) for e in entries(conn, U1)] == [
        ("ананас консервированный", 100), ("сметана", 100), ("курица", 300), ("рис", 200)]
    repo.attach_bot_message(conn, reply.action_ids, 702)
    await router.on_callback(U1, "u", 702, NOW)  # undo the replacement: the original chicken is back
    assert [(e["name"], e["amount"]) for e in entries(conn, U1)][0] == ("курица", 500)


async def test_edit_buttons_of_another_user_are_refused(router, ai, conn):
    await voice_logged(router, ai, conn)
    menu = await router.on_callback(U1, "ed", 700, NOW)
    chicken = data(menu.edit_markup)[0].split(":")[1]
    reply = await router.on_callback(U2, f"er:{chicken}", 700, NOW)
    assert "уже удалена" in reply.text and len(entries(conn, U1)) == 3


async def test_edit_ingredient_of_a_dish(router, ai, conn):
    seed_three(conn)
    await write(router, ai, result("cook_start", dish_name="салат"), "начинаю готовить салат")
    reply = await say(router, ai, result("cook_add", three_items()))
    repo.attach_bot_message(conn, reply.action_ids, 703)
    assert reply.editable
    menu = await router.on_callback(U1, "ed", 703, NOW)
    cream = data(menu.edit_markup)[2].split(":")[1]
    await router.on_callback(U1, f"em:{cream}", 703, NOW)
    await write(router, ai, result("correct", correction=fix(50)), "50 г")
    did = cooking.active_for(conn, U1)["id"]
    assert [(i["name"], i["amount"]) for i in cooking.ingredients(conn, did)][2] == ("сметана", 50)


# ---------- several items: record what is possible, ask in turn ----------

async def test_items_without_weight_are_asked_one_by_one(router, ai, conn):
    seed_three(conn)
    reply = await say(router, ai, result("log_food", [item("курица"), item("ананас консервированный",
                                                                          quantity=100, unit="g"),
                                                      item("сметана")]), "курица, ананас 100 грамм, сметана")
    assert [e["name"] for e in entries(conn, U1)] == ["ананас консервированный"]
    assert "Сколько «курица»?" in reply.text and "потом спрошу про: сметана" in reply.text
    assert reply.editable and "Всё верно?" not in reply.text  # a question is open: no "is it right?"
    p = repo.get_pending(conn, U1)
    assert p["name"] == "курица" and p["rest"]["items"][0]["name"] == "сметана" and p["created_at"]

    reply = await write(router, ai, result("answer", [item("", quantity=500, unit="g")]), "500 г")
    assert "курица 500 г" in reply.text and "Сколько «сметана»?" in reply.text
    assert repo.get_pending(conn, U1)["name"] == "сметана" and "rest" not in repo.get_pending(conn, U1)

    reply = await write(router, ai, result("answer", [item("", quantity=100, unit="g")]), "100 г")
    assert "сметана 100 г" in reply.text
    assert [e["name"] for e in entries(conn, U1)] == ["ананас консервированный", "курица", "сметана"]
    assert repo.get_pending(conn, U1) is None


async def test_queue_survives_a_repeated_question(router, ai, conn):
    seed_three(conn)
    await write(router, ai, result("log_food", [item("курица"), item("сметана")]), "курица и сметана")
    assert entries(conn, U1) == [] and repo.get_pending(conn, U1)["rest"]["items"][0]["name"] == "сметана"
    await write(router, ai, result("answer", [item("")]), "не знаю")  # asked again about the chicken
    assert repo.get_pending(conn, U1)["rest"]["items"][0]["name"] == "сметана"
    await write(router, ai, result("answer", [item("", quantity=500, unit="g")]), "500")
    await write(router, ai, result("answer", [item("", quantity=100, unit="g")]), "100")
    assert [e["name"] for e in entries(conn, U1)] == ["курица", "сметана"]


# ---------- AI client and Telegram wiring ----------

@respx.mock
async def test_transcribe_sends_audio_and_counts_cost_by_duration(settings, conn, http, monkeypatch):
    async def instant(_):
        return None
    monkeypatch.setattr(client_mod.asyncio, "sleep", instant)
    route = respx.post("https://api.openai.com/v1/audio/transcriptions").mock(
        return_value=httpx.Response(200, json={"text": "  курица   500 грамм "}))
    text = await AIClient(settings, conn, http).transcribe(b"OggS-audio", 30, U1)
    assert text == "курица 500 грамм"
    req = route.calls[0].request
    body = req.content
    assert b"OggS-audio" in body and b"gpt-transcribe" in body and b'filename="voice.ogg"' in body
    assert req.headers["Authorization"] == "Bearer test-key" and str(U1).encode() not in body
    row = conn.execute("SELECT * FROM ai_usage").fetchone()
    assert row["purpose"] == "transcribe" and row["ok"] == 1
    assert row["cost_usd"] == pytest.approx(30 / 60 * 0.0045)

    secret = "Project proj_SECRET does not have access to model gpt-transcribe"
    respx.post("https://api.openai.com/v1/audio/transcriptions").mock(return_value=httpx.Response(
        403, json={"error": {"message": secret, "code": "model_not_found"}}))
    with pytest.raises(AIError) as err:
        await AIClient(settings, conn, http).transcribe(b"x", 3, U1)
    assert err.value.status == 403 and str(err.value) == "AI HTTP 403 (model_not_found)"  # no message text
    assert conn.execute("SELECT ok FROM ai_usage ORDER BY id DESC").fetchone()["ok"] == 0


class FakeBot:
    def __init__(self):
        self.sent = []

    async def download(self, file_id, destination):
        destination.write(b"audio:" + file_id.encode())

    async def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append((text, reply_markup))
        return SimpleNamespace(message_id=800 + len(self.sent))


async def test_voice_from_inbox_is_downloaded_transcribed_and_answered(router, ai, conn, settings):
    seed_three(conn)
    repo.insert_inbox(conn, chat_id=1, message_id=9, user_id=U1, media_group_id=None, text=None,
                      photo_file_ids=[], reply_to_message_id=None, voice_file_id="VOICE1", voice_seconds=7)
    ai.transcripts.append(VOICE)
    ai.results.append(result("log_food", three_items()))
    app = handlers.App(settings=settings, conn=conn, router=router, bot=FakeBot())
    await handlers.process_user(app, U1, 1)
    assert ai.calls[0] == ("transcribe", (b"audio:VOICE1", 7.0))
    text, markup = app.bot.sent[0]
    assert "Расслышал" in text
    assert [b.callback_data for b in markup.inline_keyboard[-1]] == ["ed", "u"]
    assert conn.execute("SELECT status FROM inbox").fetchone()[0] == "done"
    assert len(entries(conn, U1)) == 3
    attached = conn.execute("SELECT COUNT(*) FROM action_log WHERE bot_message_id = 801").fetchone()[0]
    assert attached == 3  # "✏️ Изменить" / "↩️ Отменить" find the entries by this message
