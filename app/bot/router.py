"""Turns a validated AIResult into actions. Telegram-independent (testable with a fake AI).

Only intents from the closed list in app/ai/schemas.py are executed.
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from rapidfuzz import fuzz

from app import portions, repo
from app.ai.client import AIClient, AIError, BudgetExceeded, RateLimited
from app.ai.schemas import AIResult, Correction, FoodItem
from app.bot import render
from app.config import Settings
from app.db import iso, parse_iso, tx, utcnow
from app.i18n import tr
from app.lookup.resolver import Invalid, NotFound, Resolved, Resolver
from app.nutrition import (
    InvalidAmount, NeedsDensity, NeedsPieceWeight, NutritionError, average_of_days, net_weight, parse_scale,
    pieces_to_grams,
)
from app.services import cooking, corrections, diary, products
from app.textnorm import norm

log = logging.getLogger(__name__)

Qty = tuple[float, str]  # (value, unit) with unit in g|kg|ml|l|pcs


@dataclass
class Reply:
    text: str
    buttons: list[list[tuple[str, str]]] = field(default_factory=list)  # rows of (label, callback_data)
    action_ids: list[int] = field(default_factory=list)
    editable: bool = False  # "✏️ Изменить" next to "↩️ Отменить" (PROJECT §3.1a)
    edit_markup: list[list[tuple[str, str]]] | None = None  # callback: replace the pressed message's keyboard

    @property
    def undoable(self) -> bool:
        return bool(self.action_ids)


class Ask(Exception):
    """Missing data: ask the user and remember what we were doing."""

    def __init__(self, text: str, pending: dict | None, buttons: list[list[tuple[str, str]]] | None = None):
        super().__init__(text)
        self.text, self.pending, self.buttons = text, pending, buttons or []


@dataclass
class Batch:
    texts: list[str]
    images_b64: list[str]
    photo_barcode: str | None = None
    reply_to_message_id: int | None = None
    inbox_ids: list[int] = field(default_factory=list)  # marked done in the same transaction
    voices: list[tuple[bytes, float]] = field(default_factory=list)  # (OGG audio, seconds); never stored
    transcript: str | None = None  # set by handle_batch after transcription


CANCEL_WORDS = ("отмена", "отменить", "не надо", "нет", "cancel", "no", "stop")


def edit_row() -> list[tuple[str, str]]:
    return [(tr("✏️ Изменить"), "ed"), (tr("↩️ Отменить"), "u")]
ENTRY_KINDS = ("diary_add", "ingredient_add")


PENDING_TTL = timedelta(minutes=30)
# The user's own words that food was eaten/drunk (not an ingredient): checked by code, not by the model.
_ATE = re.compile(
    r"\b(с[ъь]ел\w*|поел\w*|ел|ела|покушал\w*|скушал\w*|кушал\w*|выпил\w*|пил|пила|перекус\w*|"
    r"завтрак\w*|обед\w*|ужин\w*|вчера|ate|eaten|drank|apēd\w*|izdzēr\w*)\b")
KEEP_PENDING_INTENTS = ("show_today", "show_week", "show_yesterday", "other", "unclear")


def quantity_of(item: FoodItem, trust_any_quantity: bool = False, stated_piece_g: float | None = None) -> Qty | None:
    """Weight from the scale (parsed by code) or from the user's text. Never guessed.

    trust_any_quantity: the message is an answer to "сколько?", so a bare number+unit is the user's text.
    stated_piece_g: weight of one piece found in the user's text by code (fallback for item.piece_g).
    """
    value: float | None = None
    unit: str | None = None
    if item.scale_raw:
        parsed = parse_scale(item.scale_raw)
        if parsed:
            value, unit = parsed
    allowed_sources = ("text", "package", "none") if trust_any_quantity else ("text", "package")
    if value is None and item.quantity and item.unit and item.quantity_source in allowed_sources:
        value, unit = item.quantity, item.unit
    if value is None or value <= 0:
        return None
    piece_g = item.piece_g or stated_piece_g
    if unit == "pcs" and piece_g:  # "2 яйца по 67 г": the user's weight beats any standard one
        try:
            return pieces_to_grams(value, piece_g), "g"
        except InvalidAmount:
            return None
    if item.tare_g and unit in ("g", "kg"):
        grams = value * (1000 if unit == "kg" else 1)
        try:
            return net_weight(grams, item.tare_g), "g"
        except InvalidAmount:
            return None
    return value, unit


def _final_weight_g(result: AIResult) -> float | None:
    fw = result.final_weight
    value: float | None = None
    if fw and fw.scale_raw:
        parsed = parse_scale(fw.scale_raw)
        if parsed and parsed[1] == "g":
            value = parsed[0]
    if value is None and fw and fw.quantity and fw.unit:
        value = fw.quantity * (1000 if fw.unit == "kg" else 1)
    if value is None and result.items:  # dish photographed on the scale
        q = quantity_of(result.items[0])
        if q and q[1] in ("g", "kg"):
            value = q[0] * (1000 if q[1] == "kg" else 1)
    if value is not None and fw and fw.tare_g:
        value = value - fw.tare_g
    return value if value and value > 0 else None


class Router:
    def __init__(self, conn: sqlite3.Connection, settings: Settings, ai: AIClient, resolver: Resolver):
        self.conn, self.s, self.ai, self.resolver = conn, settings, ai, resolver
        self.lock = asyncio.Lock()  # one writer at a time (single shared SQLite connection)

    # ================= entry points =================

    # All DB access goes through self.lock: the SQLite connection is shared and a transaction
    # may stay open across awaits (USDA/OFF/AI lookups). For two users full serialization is fine.

    async def handle_batch(self, user_id: int, batch: Batch, now: datetime) -> Reply:
        async with self.lock:
            if batch.voices:
                try:
                    heard = [await self.ai.transcribe(audio, sec, user_id) for audio, sec in batch.voices]
                except AIError as e:
                    if e.status in (401, 403, 404):  # the key may not use the transcription model
                        log.warning("transcription failed: %s", e)
                        return Reply(tr("🎤 Голосовые сейчас недоступны: у API-ключа нет доступа к модели расшифровки ({ai_transcribe_model}). Напиши текстом.", ai_transcribe_model=self.s.ai_transcribe_model))
                    return _ai_error_reply(e)
                finally:
                    batch.voices = []  # audio is never kept
                transcript = " ".join(t for t in heard if t)
                if not transcript:
                    return Reply(tr("🎤 Не расслышал. Повтори, пожалуйста, или напиши текстом."))
                batch.transcript = transcript
                batch.texts = [*batch.texts, transcript]
            reply = await self._handle(user_id, batch, now)
            self._mark_editable(reply, voice=batch.transcript is not None)
            if batch.transcript:
                heard = batch.transcript if len(batch.transcript) <= 500 else batch.transcript[:500] + "…"
                reply.text = tr("🎤 Расслышал: «{heard}»\n\n{text}", heard=heard, text=reply.text)
                if reply.editable and repo.get_pending(self.conn, user_id) is None:  # not while asking something
                    reply.text += tr("\n\nВсё верно?")
            return reply

    async def _handle(self, user_id: int, batch: Batch, now: datetime) -> Reply:
        user = repo.get_user(self.conn, user_id)
        pending = repo.get_pending(self.conn, user_id)
        if (pending and pending.get("kind") in ("dish_rename", "need_dish_name") and batch.texts
                and not batch.images_b64 and not _expired(pending, now)):
            text = " ".join(batch.texts)  # the user's own text is the name: no AI call
            if pending["kind"] == "dish_rename":
                return await self._run(user_id, lambda u: self._rename(u, pending, text), batch.inbox_ids)
            return await self._run(user_id, lambda u: self._name_new_dish(u, pending, text, now), batch.inbox_ids)
        try:
            result = await self.ai.extract(self.context(user, batch, now), batch.texts, batch.images_b64, user_id)
        except AIError as e:
            return _ai_error_reply(e)
        return await self._run(user_id, lambda user: self._dispatch(user, result, batch, now), batch.inbox_ids)

    def _mark_editable(self, reply: Reply | None, voice: bool) -> None:
        """A voice message or 2+ recorded items get "✏️ Изменить" (PROJECT §3.1a)."""
        if reply is None or not reply.action_ids:
            return
        marks = ",".join("?" * len(reply.action_ids))
        n = self.conn.execute(
            f"SELECT COUNT(*) FROM action_log WHERE id IN ({marks}) AND kind IN ('diary_add', 'ingredient_add')",
            reply.action_ids).fetchone()[0]
        reply.editable = reply.editable or n >= 2 or (voice and n >= 1)

    async def command(self, user_id: int, fn) -> Reply | None:
        """Run a synchronous router action (button/command) in one transaction under the lock."""
        async def action(user):
            return fn(user)
        async with self.lock:
            return await self._run(user_id, action)

    async def execute(self, user_id: int, result: AIResult, batch: Batch, now: datetime) -> Reply:
        """Execute an already extracted result (used by tests and tools)."""
        async with self.lock:
            return await self._run(user_id, lambda user: self._dispatch(user, result, batch, now))

    async def on_callback(self, user_id: int, data: str, message_id: int, now: datetime) -> Reply | None:
        async with self.lock:
            reply = await self._run(user_id, lambda user: self._callback(user, data, message_id, now))
            self._mark_editable(reply, voice=False)
            return reply

    async def _run(self, user_id: int, action, inbox_ids: list[int] | None = None) -> Reply | None:
        """One transaction. A question (Ask) is a normal outcome: work done so far is committed."""
        try:
            with tx(self.conn):
                user = repo.get_user(self.conn, user_id)
                try:
                    reply = await action(user)
                except Ask as ask:
                    if ask.pending is not None:
                        ask.pending["created_at"] = iso(utcnow())
                    repo.set_pending(self.conn, user_id, ask.pending)
                    reply = Reply(ask.text, ask.buttons)
                if inbox_ids:  # a crash after commit must not reprocess the same messages
                    repo.mark_inbox(self.conn, inbox_ids, "done")
                return reply
        except corrections.CannotUndo as e:
            return Reply(tr("Не могу отменить: {e}.", e=e))
        except (AIError, NutritionError) as e:
            log.warning("action failed: %s", e)
            return Reply(tr("⚠️ Не получилось выполнить действие. Попробуй сформулировать иначе."))

    # ================= context for the model =================

    def context(self, user: sqlite3.Row, batch: Batch, now: datetime) -> list[str]:
        conn = self.conn
        uid = user["telegram_id"]
        lines = [tr("Сейчас: {x}", x=now.astimezone(_tz(self.s)).strftime('%Y-%m-%d %H:%M'))]
        active = cooking.active_for(conn, uid)
        if active:
            ings = cooking.ingredients(conn, active["id"])
            comp = ", ".join(f"{r['name']} {render.amount(r['amount'], r['unit'])}" for r in ings) or tr("пока пусто")
            lines.append(tr("Пользователь сейчас готовит «{name}». Состав: {comp}", name=active['name'], comp=comp))
        else:
            lines.append(tr("Активного блюда нет"))
        others = [d for d in cooking.cooking_dishes(conn) if not active or d["id"] != active["id"]]
        if others:
            lines.append(tr("Другой пользователь готовит: ") + ", ".join(f"«{d['name']}»" for d in others))
        leftovers = cooking.portion_candidates(conn, None, now)
        if leftovers:
            lines.append(tr("Готовые блюда с остатком: ") + ", ".join(f"«{d['name']}»" for d in leftovers[:5]))
        pending = repo.get_pending(conn, uid)
        if pending and pending.get("question"):
            lines.append(tr("Бот ждёт ответа на вопрос: {question}", question=pending['question']))
        if pending and pending.get("kind") == "edit_entry":
            action = conn.execute("SELECT * FROM action_log WHERE id = ?", (pending["action_id"],)).fetchone()
            desc = self._describe_action(action) if action else None
            if desc:
                lines.append(tr("Пользователь исправляет одну запись: {desc}", desc=desc))
        if batch.transcript:
            lines.append(tr("Сообщение пользователя — расшифровка голосового: возможны ошибки распознавания"))
        if batch.reply_to_message_id:
            target = corrections.target_for_reply(conn, uid, batch.reply_to_message_id)
            desc = self._describe_action(target) if target else None
            lines.append(tr("Сообщение — ответ на сообщение бота") + (tr(" о записи: {desc}", desc=desc) if desc else ""))
        recent = conn.execute(
            """SELECT * FROM action_log WHERE user_id = ? AND undone_at IS NULL
                   AND kind IN ('diary_add', 'ingredient_add') ORDER BY id DESC LIMIT 3""", (uid,)
        ).fetchall()
        if recent:
            lines.append(tr("Последние записи: ") + "; ".join(filter(None, (self._describe_action(a) for a in recent))))
        return lines

    def _describe_action(self, action: sqlite3.Row) -> str | None:
        table = "diary_entries" if action["kind"] == "diary_add" else "dish_ingredients"
        row = self.conn.execute(f"SELECT name, amount, unit FROM {table} WHERE id = ?", (action["entity_id"],)).fetchone()
        if not row:
            return None
        where = tr("дневник") if table == "diary_entries" else tr("блюдо")
        return f"{row['name']} {render.amount(abs(row['amount']), row['unit'])} ({where})"

    # ================= dispatch =================

    async def _dispatch(self, user: sqlite3.Row, r: AIResult, batch: Batch, now: datetime) -> Reply:
        uid = user["telegram_id"]
        pending = repo.get_pending(self.conn, uid)
        if pending and _expired(pending, now):
            pending = None  # an old question is not answered by a new message
            repo.set_pending(self.conn, uid, None)
        if pending and self._answers_pending(pending, r):
            repo.set_pending(self.conn, uid, None)
            return await self._then_rest(user, pending, lambda: self._resume(user, pending, r, batch, now), now)
        if r.intent not in KEEP_PENDING_INTENTS:
            repo.set_pending(self.conn, uid, None)  # a new request replaces an unanswered question

        match r.intent:
            case "log_food":
                if self._partner_cooking_and_unclear(user, r, batch):  # the code decides, not the model's intent
                    self._ask_where(r, batch, cooking.cooking_dishes(self.conn))
                return await self._add_items(user, r.items, "diary", None, r.day_offset, batch, now)
            case "cook_add":
                return await self._cook_add(user, r, batch, now)
            case "cook_start":
                return await self._cook_start(user, r, batch, now)
            case "cook_join":
                return self._cook_join(user, r.dish_name, now)
            case "cook_finish":
                return self._cook_finish(user, r, now)
            case "dish_final_weight":
                return self._dish_final_weight(user, r, now)
            case "dish_leftover_gone":
                return self._leftover_gone(user, r.dish_name, now)
            case "correct":
                return await self._correct(user, r, batch, now)
            case "delete":
                return self._delete(user, r, batch, now)
            case "undo":
                return self._undo(corrections.last_group(self.conn, uid, now), now)
            case "show_today":
                return self.today_reply(user, now, 0)
            case "show_yesterday":
                return self.today_reply(user, now, -1)
            case "show_week":
                return self.week_reply(user, now)
            case "set_goals":
                return self._set_goals(user, r)
            case "set_day_start":
                return self.set_day_start(user, r.day_start_hour)
            case "answer":
                return Reply(tr("Не понял, к чему это относится. Напиши полностью, например «съел банан 130 г»."))
            case "unclear":  # the model's question is remembered so the next message is read as its answer
                q = r.question or tr("Не понял. Напиши, например: «съел банан 130 г».")
                raise Ask(q, {"kind": "clarify", "question": q})
            case _:
                return Reply(tr(render.HELP))

    def _answers_pending(self, pending: dict, r: AIResult) -> bool:
        if pending.get("kind") == "clarify":  # only context for the model; its new intent is executed as usual
            return False
        if pending.get("kind") == "edit_entry":
            return r.intent in ("correct", "delete", "log_food", "cook_add", "answer")
        if r.intent == "answer":
            return True
        if pending.get("kind") == "need_quantity" and r.intent in ("log_food", "cook_add") and len(r.items) == 1:
            it = r.items[0]
            same = fuzz.ratio(norm(it.name), norm(pending.get("name"))) >= 80 or not norm(it.name)
            return same and quantity_of(it) is not None and it.label is None
        if pending.get("kind") == "need_label" and r.items and r.items[0].label is not None:
            return True
        if pending.get("kind") == "need_final_weight" and r.intent in ("cook_finish", "dish_final_weight"):
            return True
        return False

    async def _resume(self, user: sqlite3.Row, p: dict, r: AIResult, batch: Batch, now: datetime) -> Reply:
        kind = p.get("kind")
        if kind == "need_quantity":
            answer = r.items[0] if r.items else None
            product = products.get(self.conn, p["product_id"]) if p.get("product_id") else None
            bare = _bare_number(batch.texts)
            if bare is not None:  # "500" answers "Сколько …?" in the unit the question asked for
                qty = (bare, "ml" if product is not None and product["basis"] == "ml" else "g")
            else:
                qty = quantity_of(answer, True, portions.piece_weight_in_text(" ".join(batch.texts))) if answer else None
            if qty is None:  # "не знаю" etc.: ask differently instead of repeating; weight is never guessed
                q = tr("Без веса не посчитаю. Напиши вес в граммах — можно примерно, например «120 г».")
                raise Ask(q, p | {"question": q})
            if p.get("target") == "portion":
                dish = cooking.get(self.conn, p["dish_id"])
                return self._portion(user, dish, qty, p.get("day_offset", 0), now)
            dish = cooking.get(self.conn, p["dish_id"]) if p.get("dish_id") else None
            return self._finish_add(user, product, qty, p["target"], dish, p.get("loss", False),
                                    p.get("day_offset", 0), now, [], piece_hint=_piece_hint(answer, batch.texts))
        if kind == "need_label":
            item = FoodItem.model_validate(p["item"])
            new = r.items[0] if r.items else None
            if new is not None:
                item = item.model_copy(update={"label": new.label, "barcode": new.barcode or item.barcode,
                                               "brand": new.brand or item.brand})
            dish = cooking.get(self.conn, p["dish_id"]) if p.get("dish_id") else None
            qty = tuple(p["qty"]) if p.get("qty") else (quantity_of(new) if new else None)
            return await self._add_one(user, item, qty, p["target"], dish, p.get("day_offset", 0), batch, now,
                                       p.get("piece_hint"))
        if kind == "need_final_weight":
            weight = _final_weight_g(r)
            dish = cooking.get(self.conn, p["dish_id"])
            if dish is not None and dish["status"] == "done":  # correcting a finished dish from its card
                if weight is None:
                    raise Ask(p["question"], p)
                return self._set_dish_weight(user, dish, weight)
            if weight is None and not (r.final_weight and r.final_weight.unknown):
                raise Ask(p["question"], p, p.get("buttons"))
            return self._finish_dish(user, p["dish_id"], weight, now)
        if kind == "choose_dish":
            ids = p["dish_ids"]
            if r.choice and 1 <= r.choice <= len(ids):
                dish = cooking.get(self.conn, ids[r.choice - 1])
                qty = tuple(p["qty"]) if p.get("qty") else None
                return self._portion(user, dish, qty, p.get("day_offset", 0), now)
            raise Ask(p["question"], p, p.get("buttons"))
        if kind == "confirm_join":  # typed answer instead of a button
            t = norm(" ".join(batch.texts))
            if t.startswith(("нет", "не ", "в дневник", "дневник", "себе", "мне", "no", "diary", "my diary", "me")):
                return await self._place_items(user, p, None, now)
            if t.startswith(("да", "в блюдо", "добав", "yes", "dish", "to the dish", "add")) and len(p["dish_ids"]) == 1:
                return await self._place_items(user, p, p["dish_ids"][0], now)
            raise Ask(p["question"], p, p.get("buttons"))
        if kind == "edit_entry":
            return await self._edit_entry(user, p, r, batch, now)
        return Reply(tr("Не понял ответ. Повтори, пожалуйста, полностью."))

    async def _then_rest(self, user: sqlite3.Row, p: dict, answer, now: datetime) -> Reply:
        """Run the answer to question `p`, then continue with the items queued behind it (PROJECT §3.1)."""
        rest = p.get("rest")
        try:
            rep = await answer()
        except Ask as ask:  # asked again about the same item: keep the queue
            if rest and ask.pending is not None:
                ask.pending.setdefault("rest", rest)
            raise
        if not rest:
            return rep
        dish = cooking.get(self.conn, rest["dish_id"]) if rest.get("dish_id") else None
        items = [FoodItem.model_validate(x) for x in rest["items"]]
        if rest["target"] == "dish" and (dish is None or dish["status"] == "archived"):
            return Reply(rep.text + tr("\nБлюдо уже удалено — не добавлено: ") + ", ".join(_title(i) for i in items),
                         rep.buttons, rep.action_ids)
        try:
            more = await self._add_items(user, items, rest["target"], dish, rest.get("day_offset", 0),
                                         Batch([], []), now)
        except Ask as ask:
            self._set_pending(user, ask.pending)
            return Reply(rep.text + "\n❓ " + ask.text, ask.buttons, rep.action_ids)
        return Reply(rep.text + "\n" + more.text, more.buttons, rep.action_ids + more.action_ids)

    def _set_pending(self, user: sqlite3.Row, pending: dict | None) -> None:
        if pending is not None:
            pending.setdefault("created_at", iso(utcnow()))
        repo.set_pending(self.conn, user["telegram_id"], pending)

    # ================= adding food =================

    async def _add_items(
        self, user: sqlite3.Row, items: list[FoodItem], target: str, dish: sqlite3.Row | None,
        day_offset: int, batch: Batch, now: datetime,
    ) -> Reply:
        if not items:
            return Reply(tr("Не увидел, что добавить. Напиши, например: «банан 130 г»."))
        lines: list[str] = []
        action_ids: list[int] = []
        deferred: list[tuple[FoodItem, Ask]] = []  # need a question: asked one by one, the rest is queued
        for i, item in enumerate(items):
            # size words ("крупные", "XL") from the message text only when it is about this one item
            texts = batch.texts if len(items) == 1 else []
            hint = _piece_hint(item, texts)
            qty = quantity_of(item, stated_piece_g=portions.piece_weight_in_text(" ".join(texts)))
            try:
                rep = await self._add_one(user, item, qty, target, dish, day_offset,
                                          batch if i == 0 else Batch([], []), now, hint)
            except Ask as ask:
                deferred.append((item, ask))
                continue
            lines.append(rep.text)
            action_ids += rep.action_ids
        if not deferred:
            return Reply("\n".join(lines) + self._footer(user, target, dish, now), [], action_ids)
        ask = deferred[0][1]
        queued = [it for it, _ in deferred[1:]]
        text = ask.text
        if queued and ask.pending is not None:
            ask.pending["rest"] = {"items": [it.model_dump() for it in queued], "target": target,
                                   "dish_id": dish["id"] if dish else None, "day_offset": day_offset}
            text += tr("\n(потом спрошу про: ") + ", ".join(_title(it) for it in queued) + ")"
        if not action_ids:
            raise Ask(text, ask.pending, ask.buttons)
        self._set_pending(user, ask.pending)  # keep what was added; ask about the rest
        lines.append("❓ " + text)
        return Reply("\n".join(lines), ask.buttons, action_ids)

    def _footer(self, user: sqlite3.Row, target: str, dish: sqlite3.Row | None, now: datetime) -> str:
        if target == "dish" and dish is not None:
            n = len(cooking.ingredients(self.conn, dish["id"]))
            return "\n" + render.dish_header(cooking.get(self.conn, dish["id"]), n)
        day = diary.today(user, now, self.s.timezone)
        return "\n" + render.day_summary(diary.totals(diary.entries_for_day(self.conn, user["telegram_id"], day)), user)

    async def _add_one(
        self, user: sqlite3.Row, item: FoodItem, qty: Qty | None, target: str, dish: sqlite3.Row | None,
        day_offset: int, batch: Batch, now: datetime, piece_hint: str | None = None,
    ) -> Reply:
        uid = user["telegram_id"]
        if target == "diary" and item.is_cooked_dish:
            dishes = cooking.portion_candidates(self.conn, item.name, now)
            if len(dishes) == 1:
                return self._portion(user, dishes[0], qty, day_offset, now, footer=False)
            if len(dishes) > 1:
                options = dishes[:5]
                q = tr("Какое блюдо? ") + "; ".join(f"{i + 1}. {d['name']}" for i, d in enumerate(options))
                buttons = [[(f"{i + 1}. {d['name']}", f"pd:{d['id']}")] for i, d in enumerate(options)]
                raise Ask(q, {"kind": "choose_dish", "dish_ids": [d["id"] for d in options],
                              "qty": list(qty) if qty else None, "day_offset": day_offset, "question": q,
                              "buttons": buttons}, buttons)
        res = await self.resolver.resolve(item, uid, batch.photo_barcode)
        if isinstance(res, Invalid):
            return Reply(tr("⚠️ {name}: {reason}. Пришли фото этикетки ещё раз, чётче.", name=item.name, reason=res.reason))
        if isinstance(res, NotFound):
            q = tr("Не нашёл КБЖУ для «{x}». Пришли фото этикетки или нажми «≈ примерно».", x=_title(item))
            token = secrets.token_hex(4)
            raise Ask(q, {"kind": "need_label", "item": item.model_dump(), "target": target,
                          "dish_id": dish["id"] if dish else None, "qty": list(qty) if qty else None,
                          "loss": item.is_loss, "day_offset": day_offset, "question": q, "token": token,
                          "piece_hint": piece_hint},
                      [[(tr("≈ Примерно"), f"est:{token}")]])
        return self._finish_add(user, res.product, qty, target, dish, item.is_loss, day_offset, now,
                                res.warnings, res, piece_hint)

    def _finish_add(
        self, user: sqlite3.Row, product: sqlite3.Row, qty: Qty | None, target: str, dish: sqlite3.Row | None,
        loss: bool, day_offset: int, now: datetime, warnings: list[str], res: Resolved | None = None,
        piece_hint: str | None = None,
    ) -> Reply:
        uid = user["telegram_id"]
        base = {"kind": "need_quantity", "product_id": product["id"], "name": product["name"], "target": target,
                "dish_id": dish["id"] if dish else None, "loss": loss, "day_offset": day_offset}
        if qty is None:
            if product["basis"] == "ml":
                q = tr("Сколько «{name}»? Напиши объём в мл (например, 330 мл).", name=product['name'])
            else:
                q = tr("Сколько «{name}»? Напиши вес (например, 150 г) или пришли фото весов.", name=product['name'])
            raise Ask(q, base | {"question": q})
        note = ""
        if qty[1] == "pcs" and not product["piece_weight_g"]:  # eggs, fruit: standard weight from code, "≈"
            std = portions.standard_piece(products.names_of(self.conn, product), piece_hint)
            if std is not None:
                product = products.with_piece_weight(product, std.grams)
                note = render.standard_piece_note(qty[0], std)
        try:
            if target == "dish":
                _, aid, p, dup = cooking.add_ingredient(self.conn, dish["id"], product, qty[0], qty[1], uid, now, loss)
                recalculated = cooking.recalc(self.conn, dish["id"])
            else:
                _, aid, p, dup = diary.add_product(self.conn, user, product, qty[0], qty[1], now,
                                                   self.s.timezone, day_offset)
                recalculated = 0
        except NeedsDensity:
            q = tr("«{name}» считается на 100 {x}. Сколько это в {x2}?", name=product['name'], x=tr('мл') if product['basis'] == 'ml' else tr('г'), x2=tr('мл') if product['basis'] == 'ml' else tr('граммах'))
            raise Ask(q, base | {"question": q}) from None
        except NeedsPieceWeight:  # the answer is the total weight of all pieces
            q = (tr("Сколько весят {x} шт «{name}» вместе? Напиши вес в граммах — можно примерно.", x=render.num(qty[0]), name=product['name']))
            raise Ask(q, base | {"question": q}) from None
        prefix = "➖ " if loss else ("✅ " if target == "diary" else "➕ ")
        text = prefix + render.food_line(product["name"], p.amount, p.unit, p.nutrients, p.approximate,
                                         render.product_source(product)) + note
        if res is not None and res.updated:
            old = tr(" (было {x} на 100)", x=render.macros(res.previous)) if res.previous else ""
            text += tr("\n↻ КБЖУ продукта в общей базе обновлено по этикетке{old}. Если это другой продукт — «Отменить».", old=old)
        if dup:
            text += tr("\n⚠️ Похоже на повтор — если это дубль, нажми «Отменить».")
        if warnings or product["trust"] == "approximate":
            text += tr("\n⚠️ Данные приблизительные или нестандартные — проверь по этикетке.")
        if recalculated:
            text += tr("\n↻ Блюдо уже было готово: пересчитано, обновлено порций: {recalculated}", recalculated=recalculated)
        if day_offset:
            text += tr(" (вчера)")
        ids = (res.action_ids if res else []) + [aid]
        return Reply(text, [], ids)

    def _portion(self, user: sqlite3.Row, dish: sqlite3.Row, qty: Qty | None, day_offset: int,
                 now: datetime, footer: bool = True) -> Reply:
        grams = None
        if qty and qty[1] in ("g", "kg"):
            grams = qty[0] * (1000 if qty[1] == "kg" else 1)
        if grams is None:
            q = tr("Сколько грамм «{name}»?", name=dish['name'])
            raise Ask(q, {"kind": "need_quantity", "target": "portion", "dish_id": dish["id"],
                          "name": dish["name"], "day_offset": day_offset, "question": q})
        _, aid, n, dup = diary.add_dish_portion(self.conn, user, dish, grams, now, self.s.timezone, day_offset)
        left = cooking.remaining(self.conn, cooking.get(self.conn, dish["id"]))
        text = "✅ " + render.food_line(dish["name"], grams, "g", n, dish["final_weight_kind"] == "estimated", tr("блюдо"))
        if left is not None:
            text += tr("\nОсталось: {x} г", x=render.num(max(left, 0), 0)) + (tr(" ⚠️ съедено больше, чем весило блюдо") if left < 0 else "")
        if dup:
            text += tr("\n⚠️ Похоже на повтор — если это дубль, нажми «Отменить».")
        if footer:
            text += self._footer(user, "diary", None, now)
        return Reply(text, [], [aid])

    # ================= cooking =================

    async def _cook_add(self, user: sqlite3.Row, r: AIResult, batch: Batch, now: datetime) -> Reply:
        uid = user["telegram_id"]
        dish = cooking.active_for(self.conn, uid)
        if dish is None:
            cooking_now = cooking.cooking_dishes(self.conn)
            if cooking_now:  # the other user is cooking: never add silently — maybe it is a snack (PROJECT §3.2)
                self._ask_where(r, batch, cooking_now)
            dish = cooking.recent_finished_by(self.conn, uid, now)  # "я забыл добавить …"
        if dish is None:
            self._ask_where(r, batch, [])  # nothing is cooked: offer the diary instead of dropping the food
        return await self._add_items(user, r.items, "dish", dish, 0, batch, now)

    def _partner_cooking_and_unclear(self, user: sqlite3.Row, r: AIResult, batch: Batch) -> bool:
        """Someone else is cooking, this user is not, and their own text does not say they ate it (§3.2)."""
        if not r.items or r.day_offset or all(i.is_cooked_dish for i in r.items):
            return False
        if cooking.active_for(self.conn, user["telegram_id"]) or not cooking.cooking_dishes(self.conn):
            return False
        return not _ATE.search(norm(" ".join(batch.texts)))

    def _ask_where(self, r: AIResult, batch: Batch, dishes: list[sqlite3.Row]) -> None:
        """Ask whether the food goes into a dish being cooked or into the user's own diary. Always raises."""
        if not r.items:
            raise Ask(tr("Не увидел, что добавить. Напиши, например: «банан 130 г»."), None)
        dishes = dishes[:5]
        token = secrets.token_hex(4)
        what = ", ".join(_title(i) for i in r.items)
        if dishes:
            q = (tr("Сейчас готовится {x}. Добавить «{what}» в блюдо или записать тебе в дневник?", x=', '.join(f'«{d['name']}»' for d in dishes), what=what))
        else:
            q = tr("Сейчас ничего не готовится. Записать «{what}» тебе в дневник?", what=what)
        buttons = [[(tr("➕ В «{name}»", name=d['name'])[:60], f"cj:{token}:{d['id']}")] for d in dishes]
        buttons.append([(tr("📒 В мой дневник"), f"cd:{token}")])
        raise Ask(q, {"kind": "confirm_join", "token": token, "items": [i.model_dump() for i in r.items],
                      "dish_ids": [d["id"] for d in dishes], "texts": batch.texts,
                      "photo_barcode": batch.photo_barcode, "day_offset": r.day_offset,
                      "question": q, "buttons": buttons}, buttons)

    async def _place_items(self, user: sqlite3.Row, p: dict, dish_id: int | None, now: datetime) -> Reply:
        """Answer to _ask_where: join the dish and add, or log to the user's diary."""
        repo.set_pending(self.conn, user["telegram_id"], None)
        items = [FoodItem.model_validate(x) for x in p["items"]]
        batch = Batch(p.get("texts") or [], [], p.get("photo_barcode"))
        if dish_id is None:
            return await self._add_items(user, items, "diary", None, p.get("day_offset", 0), batch, now)
        dish = cooking.get(self.conn, dish_id)
        if dish is None or dish["status"] != "cooking":
            return Reply(tr("Это блюдо уже не готовится. Пришли продукт ещё раз."))
        aid = cooking.join(self.conn, user["telegram_id"], dish_id)
        rep = Reply(tr("👥 Присоединился к «{name}».", name=dish['name']), [], [aid])
        return await self._then_items(user, rep, items, dish, batch, now)

    def _already_cooking(self, user: sqlite3.Row) -> Reply | None:
        current = cooking.active_for(self.conn, user["telegram_id"])
        if current is None:
            return None
        return Reply(tr("Ты уже готовишь «{name}». Сначала заверши его («готово, вес …») или отмени («отмени»).", name=current['name']))

    async def _cook_start(self, user: sqlite3.Row, r: AIResult, batch: Batch, now: datetime) -> Reply:
        if busy := self._already_cooking(user):
            return busy
        name = (r.dish_name or "").strip()
        if not name:  # "начинаю готовить" without a name: the code asks and remembers (PROJECT §3.2)
            q = tr("Что готовим? Напиши название, например «плов» (или «отмена»).")
            raise Ask(q, {"kind": "need_dish_name", "items": [i.model_dump() for i in r.items],
                          "texts": batch.texts, "photo_barcode": batch.photo_barcode, "question": q})
        return await self._start_dish(user, name, r.items, batch, now)

    async def _name_new_dish(self, user: sqlite3.Row, p: dict, text: str, now: datetime) -> Reply:
        """Answer to "Что готовим?": the user's own text is the dish name (no AI call)."""
        repo.set_pending(self.conn, user["telegram_id"], None)
        name = " ".join(text.split())[:60]
        if norm(name) in CANCEL_WORDS:
            return Reply(tr("Ок, ничего не начинаю."))
        if not name:
            raise Ask(p["question"], p)
        items = [FoodItem.model_validate(x) for x in p.get("items") or []]
        return await self._start_dish(user, name, items, Batch(p.get("texts") or [], [], p.get("photo_barcode")),
                                      now)

    async def _start_dish(self, user: sqlite3.Row, name: str, items: list[FoodItem], batch: Batch,
                          now: datetime) -> Reply:
        uid = user["telegram_id"]
        if busy := self._already_cooking(user):  # started something else while we were asking
            return busy
        for d in cooking.cooking_dishes(self.conn):
            if d["started_by"] != uid and fuzz.token_set_ratio(norm(name), norm(d["name"])) >= 75:
                aid = cooking.join(self.conn, uid, d["id"])
                rep = Reply(tr("👥 Присоединился к «{name}» — его уже начал другой пользователь.", name=d['name']), [], [aid])
                return await self._then_items(user, rep, items, d, batch, now)
        did, aid = cooking.start(self.conn, uid, name, now)
        rep = Reply(tr("🍳 Начали «{name}». Присылай ингредиенты — фото или текстом.", name=name), [], [aid])
        return await self._then_items(user, rep, items, cooking.get(self.conn, did), batch, now)

    async def _then_items(self, user, rep: Reply, items: list[FoodItem], dish, batch: Batch, now: datetime) -> Reply:
        if not items:
            return rep
        try:
            more = await self._add_items(user, items, "dish", dish, 0, batch, now)
        except Ask as ask:  # keep the started/joined dish, ask about the ingredient
            self._set_pending(user, ask.pending)
            return Reply(rep.text + "\n❓ " + ask.text, ask.buttons, rep.action_ids)
        return Reply(rep.text + "\n" + more.text, more.buttons, rep.action_ids + more.action_ids)

    def _cook_join(self, user: sqlite3.Row, dish_name: str | None, now: datetime) -> Reply:
        uid = user["telegram_id"]
        active = cooking.active_for(self.conn, uid)
        options = [d for d in cooking.cooking_dishes(self.conn) if not active or d["id"] != active["id"]]
        if dish_name:
            named = [d for d in options if fuzz.token_set_ratio(norm(dish_name), norm(d["name"])) >= 70]
            options = named or options
        if not options:
            return Reply(tr("Сейчас никто не готовит. Начни своё: «начинаю готовить …»."))
        if len(options) > 1:
            return Reply(tr("К какому блюду присоединиться?"), [[(d["name"], f"jn:{d['id']}")] for d in options[:5]])
        aid = cooking.join(self.conn, uid, options[0]["id"])
        n = len(cooking.ingredients(self.conn, options[0]["id"]))
        return Reply(tr("👥 Присоединился к «{name}» ({n} ингр.). Можешь добавлять ингредиенты.", name=options[0]['name'], n=n), [], [aid])

    def _cook_finish(self, user: sqlite3.Row, r: AIResult, now: datetime) -> Reply:
        dish = cooking.active_for(self.conn, user["telegram_id"])
        if dish is None:
            cooking_now = cooking.cooking_dishes(self.conn)
            dish = cooking_now[0] if len(cooking_now) == 1 else None  # the only dish being cooked
        if dish is None:
            return Reply(tr("Нет активного блюда, которое можно завершить.") if not cooking.cooking_dishes(self.conn)
                         else tr("Готовится несколько блюд — открой нужное в /dishes и укажи итоговый вес."))
        weight = _final_weight_g(r)
        if weight is None and not (r.final_weight and r.final_weight.unknown):
            q = tr("Сколько весит готовое «{name}» (без кастрюли)? Напиши вес или пришли фото весов.", name=dish['name'])
            buttons = [[(tr("Не знаю (≈ по ингредиентам)"), f"fe:{dish['id']}")]]
            raise Ask(q, {"kind": "need_final_weight", "dish_id": dish["id"], "question": q, "buttons": buttons}, buttons)
        return self._finish_dish(user, dish["id"], weight, now)

    def _finish_dish(self, user: sqlite3.Row, dish_id: int, weight: float | None, now: datetime) -> Reply:
        dish = cooking.get(self.conn, dish_id)
        if dish["status"] != "cooking":
            return Reply(tr("«{name}» уже завершено.", name=dish['name']))
        if not cooking.ingredients(self.conn, dish_id):
            return Reply(tr("В блюде нет ни одного ингредиента — нечего завершать."))
        try:
            aid = cooking.finish(self.conn, dish_id, user["telegram_id"], weight, now)
        except cooking.NeedsFinalWeight:
            q = tr("Не могу оценить вес: у части ингредиентов неизвестна масса. Взвесь готовое блюдо и напиши вес.")
            raise Ask(q, {"kind": "need_final_weight", "dish_id": dish_id, "question": q}) from None
        dish = cooking.get(self.conn, dish_id)
        total, _ = cooking.totals(self.conn, dish_id)
        return Reply(render.dish_done(dish, cooking.per100_of_dish(dish), total), [], [aid])

    def _dish_final_weight(self, user: sqlite3.Row, r: AIResult, now: datetime) -> Reply:
        weight = _final_weight_g(r)
        dish = cooking.recent_finished_by(self.conn, user["telegram_id"], now)
        if dish is None or weight is None:
            return Reply(tr("Не понял, для какого блюда и какой вес. Пример: «итоговый вес пасты 1450» или открой блюдо в /dishes."))
        return self._set_dish_weight(user, dish, weight)

    def _set_dish_weight(self, user: sqlite3.Row, dish: sqlite3.Row, weight: float) -> Reply:
        aid, n = cooking.set_final_weight(self.conn, dish["id"], weight, user["telegram_id"])
        dish = cooking.get(self.conn, dish["id"])
        total, _ = cooking.totals(self.conn, dish["id"])
        return Reply(render.dish_done(dish, cooking.per100_of_dish(dish), total)
                     + (tr("\n↻ Обновлено порций: {n}", n=n) if n else ""), [], [aid])

    # ================= dish management (PROJECT §3.3a) =================

    def dishes_reply(self, now: datetime) -> Reply:
        rows = cooking.recent_dishes(self.conn, 10)
        if not rows:
            return Reply(tr("Блюд пока нет. Начни: «начинаю готовить …»."))
        lines, buttons = [], []
        for d in rows:
            if d["status"] == "cooking":
                n = len(cooking.ingredients(self.conn, d["id"]))
                lines.append(tr("🍳 {name} — готовится, {n} ингр.", name=d['name'], n=n))
            else:
                left = cooking.remaining(self.conn, d)
                est = d["final_weight_kind"] == "estimated"
                lines.append(tr("🍲 {name}: осталось {x} г · на 100 г {x2}", name=d['name'], x=render.num(max(left or 0, 0), 0), x2=render.macros(cooking.per100_of_dish(d), est)))
            icon = "🍳" if d["status"] == "cooking" else "🍲"
            buttons.append([(f"{icon} {d['name']}"[:60], f"dc:{d['id']}")])
        return Reply("\n".join(lines) + tr("\n\nНажми на блюдо, чтобы посмотреть состав, изменить или удалить."), buttons)

    def dish_card(self, dish: sqlite3.Row) -> Reply:
        did = dish["id"]
        ings = cooking.ingredients(self.conn, did)
        total, _ = cooking.totals(self.conn, did)
        done = dish["status"] == "done"
        text = render.dish_card(dish, ings, total, cooking.per100_of_dish(dish) if done else None,
                                cooking.remaining(self.conn, dish) if done else None)
        buttons = [[(tr("⚖️ Итоговый вес"), f"dw:{did}"), (tr("✏️ Название"), f"dr:{did}")]]
        buttons += [[(f"✖ {i['name']} {render.amount(abs(i['amount']), i['unit'])}"[:60], f"ix:{i['id']}")]
                    for i in ings[:8]]
        if done:
            buttons.append([(tr("🔁 Приготовить снова"), f"dn:{did}")])
        buttons.append([(tr("🗑 Удалить блюдо"), f"dx:{did}")])
        return Reply(text, buttons)

    def _cook_again(self, user: sqlite3.Row, dish: sqlite3.Row, now: datetime) -> Reply:
        """"🔁 Приготовить снова": a new dish with the same ingredients and weights (PROJECT §3.3a).

        Values come from the current products (a product may have been fixed since); losses are not copied.
        The list is shown with "✏️ Изменить" so last time's weights are confirmed or corrected, not assumed.
        """
        if busy := self._already_cooking(user):
            return busy
        uid = user["telegram_id"]
        did, start_aid = cooking.start(self.conn, uid, dish["name"], now)
        ids, lines, skipped = [start_aid], [], []
        for ing in cooking.ingredients(self.conn, dish["id"]):
            if ing["amount"] < 0:  # a loss belongs to that one cooking
                continue
            product = products.get(self.conn, ing["product_id"]) if ing["product_id"] else None
            try:
                if product is None:
                    raise NutritionError("no product")
                _, aid, p, _ = cooking.add_ingredient(self.conn, did, product, ing["amount"], ing["unit"], uid, now)
            except NutritionError:
                skipped.append(ing["name"])
                continue
            ids.append(aid)
            lines.append("• " + render.food_line(product["name"], p.amount, p.unit, p.nutrients, p.approximate, None))
        text = tr("🍳 Начали «{name}» как в прошлый раз:\n", name=dish['name']) + "\n".join(lines)
        if skipped:
            text += tr("\n⚠️ Не скопировал: ") + ", ".join(skipped) + tr(" — пришли заново.")
        text += (tr("\nПроверь веса: «✏️ Изменить» → позиция. Что-то ещё — пришли как обычно. В конце — «готово, вес …»."))
        return Reply(text, [], ids, editable=len(ids) > 1)

    async def _rename(self, user: sqlite3.Row, p: dict, text: str) -> Reply:
        repo.set_pending(self.conn, user["telegram_id"], None)
        name = " ".join(text.split())[:60]
        if norm(name) in CANCEL_WORDS:
            return Reply(tr("Ок, название не меняю."))
        dish = cooking.get(self.conn, p["dish_id"])
        if dish is None or dish["status"] == "archived":
            return Reply(tr("Это блюдо уже удалено."))
        if not name:
            raise Ask(p["question"], p)
        aid = cooking.rename(self.conn, dish["id"], name, user["telegram_id"])
        return Reply(f"✏️ «{dish['name']}» → «{name}».", [], [aid])

    def _leftover_gone(self, user: sqlite3.Row, dish_name: str | None, now: datetime) -> Reply:
        options = cooking.portion_candidates(self.conn, dish_name, now)
        if len(options) != 1:
            return Reply(tr("Не понял, какое блюдо закончилось.") if not options
                         else tr("Уточни название блюда: ") + ", ".join(f"«{d['name']}»" for d in options))
        aid = cooking.archive(self.conn, options[0]["id"], user["telegram_id"])
        return Reply(tr("🗑 «{name}» убрано из списка остатков.", name=options[0]['name']), [], [aid])

    # ================= corrections =================

    def _target(self, user: sqlite3.Row, r: AIResult, batch: Batch, now: datetime) -> sqlite3.Row | None:
        uid = user["telegram_id"]
        c = r.correction
        name = c.target_name if c else None
        if batch.reply_to_message_id:
            actions = [a for a in corrections.group_for_message(self.conn, uid, batch.reply_to_message_id)
                       if a["kind"] in ("diary_add", "ingredient_add") and not a["undone_at"]]
            if len(actions) == 1:
                return actions[0]
            return self._pick_by_name(actions, name) if name else None  # several items: need a name
        if c and c.target == "by_name" and name:
            actions = self.conn.execute(
                """SELECT * FROM action_log WHERE user_id = ? AND undone_at IS NULL AND created_at >= ?
                       AND kind IN ('diary_add', 'ingredient_add') ORDER BY id DESC LIMIT 30""",
                (uid, iso(now - timedelta(days=2))),
            ).fetchall()
            return self._pick_by_name(actions, name)
        return corrections.last_target(self.conn, uid, now)

    def _pick_by_name(self, actions: list[sqlite3.Row], name: str) -> sqlite3.Row | None:
        scored = []
        for a in actions:
            desc = self._describe_action(a)
            if desc:
                scored.append((fuzz.partial_ratio(norm(name), norm(desc.split(" (")[0])), a))
        good = sorted((x for x in scored if x[0] >= 80), key=lambda x: -x[0])
        return good[0][1] if good else None

    def _live(self, action: sqlite3.Row) -> sqlite3.Row | None:
        table = "diary_entries" if action["kind"] == "diary_add" else "dish_ingredients"
        return self.conn.execute(f"SELECT * FROM {table} WHERE id = ? AND deleted_at IS NULL",
                                 (action["entity_id"],)).fetchone()

    async def _correct(self, user: sqlite3.Row, r: AIResult, batch: Batch, now: datetime,
                       action: sqlite3.Row | None = None) -> Reply:
        uid = user["telegram_id"]
        action = action or self._target(user, r, batch, now)
        row = self._live(action) if action else None
        c = r.correction
        if row is None or c is None:
            return Reply(tr("Не понял, что исправить. Ответь (reply) на сообщение бота с нужной записью; если в нём несколько продуктов — назови нужный."))
        is_diary = action["kind"] == "diary_add"
        if c.new_product is not None:
            res = await self.resolver.resolve(c.new_product, uid, batch.photo_barcode)
            if not isinstance(res, Resolved):
                return Reply(tr("Не нашёл КБЖУ для «{name}». Пришли фото этикетки.", name=c.new_product.name))
            new_product = res.product
        else:
            new_product = products.get(self.conn, row["product_id"]) if row["product_id"] else None
        qty: Qty | None = None
        if c.new_scale_raw and parse_scale(c.new_scale_raw):
            qty = parse_scale(c.new_scale_raw)
        elif c.new_quantity and c.new_unit:
            qty = (c.new_quantity, c.new_unit)
        try:
            if is_diary:
                if c.new_product is not None:
                    aid, n = diary.replace_product(self.conn, row, new_product, uid)
                    if qty:
                        aid2, n = diary.change_amount(self.conn, diary.get_entry(self.conn, row["id"]), qty[0], qty[1], uid)
                        aid = [aid, aid2]
                elif qty:
                    aid, n = diary.change_amount(self.conn, row, qty[0], qty[1], uid)
                else:
                    return Reply(tr("Что именно исправить: вес или продукт?"))
                entry = diary.get_entry(self.conn, row["id"])
                ids = aid if isinstance(aid, list) else [aid]
                text = "✏️ " + render.food_line(entry["name"], entry["amount"], entry["unit"], n,
                                                bool(entry["approximate"]), None)
                return Reply(text + self._footer(user, "diary", None, now), [], ids)
            if new_product is None:
                return Reply(tr("У этого ингредиента нет продукта в базе — удали его и добавь заново."))
            amount = qty or (abs(row["amount"]), row["unit"])
            aid, n_portions, p = cooking.update_ingredient(self.conn, row["id"], new_product, amount[0], amount[1], uid)
            text = "✏️ " + render.food_line(new_product["name"], p.amount, p.unit, p.nutrients, p.approximate, None)
            if n_portions:
                text += tr("\n↻ Блюдо пересчитано, обновлено порций: {n_portions}", n_portions=n_portions)
            return Reply(text, [], [aid])
        except (NeedsDensity, NeedsPieceWeight):
            return Reply(tr("Укажи новый вес в граммах (или мл)."))

    def _delete(self, user: sqlite3.Row, r: AIResult, batch: Batch, now: datetime) -> Reply:
        action = self._target(user, r, batch, now)
        row = self._live(action) if action else None
        if row is None:
            return Reply(tr("Не нашёл, что удалить. Ответь (reply) на сообщение бота с нужной записью; если в нём несколько продуктов — назови нужный."))
        return self._delete_row(user, action, row, now)

    def _delete_row(self, user: sqlite3.Row, action: sqlite3.Row, row: sqlite3.Row, now: datetime) -> Reply:
        uid = user["telegram_id"]
        if action["kind"] == "diary_add":
            aid = diary.delete_entry(self.conn, row["id"], uid, now)
            return Reply(tr("🗑 Удалено из дневника: {name} {x}", name=row['name'], x=render.amount(row['amount'], row['unit']))
                         + self._footer(user, "diary", None, now), [], [aid])
        aid, n = cooking.delete_ingredient(self.conn, row["id"], uid, now)
        text = tr("🗑 Удалён ингредиент: {name} {x}", name=row['name'], x=render.amount(abs(row['amount']), row['unit']))
        if n:
            text += tr("\n↻ Блюдо пересчитано, обновлено порций: {n}", n=n)
        return Reply(text, [], [aid])

    # ================= "✏️ Изменить" on a multi-item / voice reply (PROJECT §3.1a) =================

    def _own_entry(self, user: sqlite3.Row, action_id: int) -> tuple[sqlite3.Row, sqlite3.Row] | None:
        """(action, live row) of an entry this user added and did not undo, else None."""
        action = self.conn.execute(
            "SELECT * FROM action_log WHERE id = ? AND user_id = ? AND undone_at IS NULL",
            (action_id, user["telegram_id"])).fetchone()
        if action is None or action["kind"] not in ENTRY_KINDS:
            return None
        row = self._live(action)
        return (action, row) if row is not None else None

    def _entry_label(self, row: sqlite3.Row) -> str:
        return f"{row['name']} {render.amount(abs(row['amount']), row['unit'])}"

    def _edit_menu(self, user: sqlite3.Row, message_id: int) -> Reply:
        rows = []
        for a in corrections.group_for_message(self.conn, user["telegram_id"], message_id):
            entry = self._own_entry(user, a["id"]) if a["kind"] in ENTRY_KINDS else None
            if entry:
                rows.append([(("✏️ " + self._entry_label(entry[1]))[:60], f"ee:{a['id']}")])
        if not rows:
            return Reply(tr("Здесь уже нечего изменять."), edit_markup=[])
        return Reply("", edit_markup=rows[:10] + [[(tr("← Назад"), "eb")]])

    async def _edit_entry(self, user: sqlite3.Row, p: dict, r: AIResult, batch: Batch, now: datetime) -> Reply:
        """Answer to "Как правильно вместо …?": weight, product, both, delete, or several items instead."""
        entry = self._own_entry(user, p["action_id"])
        if entry is None:
            return Reply(tr("Эта запись уже удалена или отменена."))
        action, row = entry
        if r.intent == "delete":
            return self._delete_row(user, action, row, now)
        if r.intent == "correct" and r.correction is not None:
            return await self._correct(user, r, batch, now, action)
        if not r.items:
            raise Ask(p["question"], p)
        if len(r.items) == 1:  # the model answered with an item instead of a correction
            it = r.items[0]
            qty = quantity_of(it, True, portions.piece_weight_in_text(" ".join(batch.texts)))
            same = not norm(it.name) or fuzz.ratio(norm(it.name), norm(row["name"])) >= 80
            if same and it.label is None and qty is None:
                raise Ask(p["question"], p)
            c = Correction(target="last", target_name=None, new_quantity=qty[0] if qty else None,
                           new_unit=qty[1] if qty else None, new_scale_raw=None,
                           new_product=None if same and it.label is None else it)
            return await self._correct(user, r.model_copy(update={"correction": c}), batch, now, action)
        # several products instead of one entry: remove it, add them in the same place
        deleted = self._delete_row(user, action, row, now)
        if action["kind"] == "diary_add":
            target, dish = "diary", None
            day_offset = -1 if row["local_date"] < diary.today(user, now, self.s.timezone).isoformat() else 0
        else:
            target, dish, day_offset = "dish", cooking.get(self.conn, row["dish_id"]), 0
        try:
            added = await self._add_items(user, r.items, target, dish, day_offset, batch, now)
        except Ask as ask:
            self._set_pending(user, ask.pending)
            return Reply(deleted.text.split("\n")[0] + "\n❓ " + ask.text, ask.buttons, deleted.action_ids)
        return Reply(deleted.text.split("\n")[0] + "\n" + added.text, added.buttons,
                     deleted.action_ids + added.action_ids)

    def undo_last(self, user: sqlite3.Row, now: datetime) -> Reply:
        return self._undo(corrections.last_group(self.conn, user["telegram_id"], now), now)

    def _undo(self, actions: list[sqlite3.Row], now: datetime) -> Reply:
        if not actions:
            return Reply(tr("Нечего отменять."))
        n = corrections.undo(self.conn, actions, now)
        return Reply(tr("↩️ Отменено.") if n else tr("Уже отменено."))

    # ================= views & settings =================

    def today_reply(self, user: sqlite3.Row, now: datetime, offset: int) -> Reply:
        day = diary.today(user, now, self.s.timezone) + timedelta(days=offset)
        rows = diary.entries_for_day(self.conn, user["telegram_id"], day)
        title = tr("Сегодня") if offset == 0 else (tr("Вчера") if offset == -1 else tr("День"))
        text = render.day_report(rows, diary.totals(rows), user, day, title)
        active = cooking.active_for(self.conn, user["telegram_id"])
        if active:
            text += "\n\n" + render.dish_header(active, len(cooking.ingredients(self.conn, active["id"])))
        return Reply(text)

    def day_reply(self, user: sqlite3.Row, day) -> Reply:
        rows = diary.entries_for_day(self.conn, user["telegram_id"], day)
        return Reply(render.day_report(rows, diary.totals(rows), user, day, tr("День")))

    def week_reply(self, user: sqlite3.Row, now: datetime) -> Reply:
        last = diary.today(user, now, self.s.timezone)
        days = diary.week(self.conn, user["telegram_id"], last)
        return Reply(render.week_report(days, last, average_of_days(days), user))

    def _set_goals(self, user: sqlite3.Row, r: AIResult) -> Reply:
        g = r.goals
        if g is None or all(v is None for v in (g.kcal, g.protein, g.fat, g.carbs)):
            return Reply(tr("Напиши цели, например: «цель 2000 ккал, белок 130, жиры 70, углеводы 220»."))
        return self.set_goals(user, g.kcal, g.protein, g.fat, g.carbs)

    def set_goals(self, user: sqlite3.Row, kcal, protein, fat, carbs) -> Reply:
        new = {k: v for k, v in (("goal_kcal", kcal), ("goal_protein", protein), ("goal_fat", fat),
                                 ("goal_carbs", carbs)) if v is not None}
        if any(v < 0 or v > 10000 for v in new.values()):
            return Reply(tr("Цели выглядят неправдоподобно."))
        before = {k: user[k] for k in new}
        repo.update_user(self.conn, user["telegram_id"], **new)
        aid = repo.log_action(self.conn, user["telegram_id"], "user_update", "users", user["telegram_id"], before, new)
        u = repo.get_user(self.conn, user["telegram_id"])
        parts = [tr("{x} ккал", x=render.num(u['goal_kcal'], 0)) if u["goal_kcal"] else None,
                 tr("Б {x}", x=render.num(u['goal_protein'], 0)) if u["goal_protein"] else None,
                 tr("Ж {x}", x=render.num(u['goal_fat'], 0)) if u["goal_fat"] else None,
                 tr("У {x}", x=render.num(u['goal_carbs'], 0)) if u["goal_carbs"] else None]
        return Reply(tr("🎯 Цели: ") + " · ".join(p for p in parts if p), [], [aid])

    def set_day_start(self, user: sqlite3.Row, hour: int | None) -> Reply:
        if hour is None or not 0 <= hour <= 12:
            return Reply(tr("Начало дня — час от 0 до 12, например /daystart 5."))
        before = {"day_start_hour": user["day_start_hour"]}
        repo.update_user(self.conn, user["telegram_id"], day_start_hour=hour)
        aid = repo.log_action(self.conn, user["telegram_id"], "user_update", "users", user["telegram_id"],
                              before, {"day_start_hour": hour})
        return Reply(tr("🕔 Новый день начинается в {hour:02d}:00. Еда до этого времени идёт в предыдущий день.", hour=hour), [], [aid])

    # ================= callbacks =================

    async def _callback(self, user: sqlite3.Row, data: str, message_id: int, now: datetime) -> Reply | None:
        uid = user["telegram_id"]
        if data == "u":
            return self._undo(corrections.group_for_message(self.conn, uid, message_id), now)
        if data == "ed":
            return self._edit_menu(user, message_id)
        if data == "eb":
            return Reply("", edit_markup=[edit_row()])
        pending = repo.get_pending(self.conn, uid)
        if data.startswith("est:"):
            if not pending or pending.get("kind") != "need_label" or pending.get("token") != data[4:]:
                return Reply(tr("Этот вопрос уже неактуален."))
            repo.set_pending(self.conn, uid, None)
            item = FoodItem.model_validate(pending["item"])
            res = await self.resolver.estimate(item, uid)
            if isinstance(res, Invalid):
                return Reply(tr("⚠️ {reason}. Пришли фото этикетки.", reason=res.reason))
            dish = cooking.get(self.conn, pending["dish_id"]) if pending.get("dish_id") else None
            qty = tuple(pending["qty"]) if pending.get("qty") else None

            async def add() -> Reply:
                return self._finish_add(user, res.product, qty, pending["target"], dish, pending.get("loss", False),
                                        pending.get("day_offset", 0), now, [], res, pending.get("piece_hint"))
            return await self._then_rest(user, pending, add, now)
        if data.startswith(("cj:", "cd:")):  # "into the dish" / "into my diary" (_ask_where)
            parts = data.split(":")
            if not pending or pending.get("kind") != "confirm_join" or pending.get("token") != parts[1]:
                return Reply(tr("Этот вопрос уже неактуален."))
            dish_id = int(parts[2]) if parts[0] == "cj" and len(parts) == 3 and parts[2].isdigit() else None
            if parts[0] == "cj" and dish_id not in pending["dish_ids"]:
                return Reply(tr("Этот вопрос уже неактуален."))
            return await self._place_items(user, pending, dish_id, now)
        kind, _, arg = data.partition(":")
        if not arg.isdigit():
            return None
        if kind in ("ee", "em", "er"):  # one entry of a multi-item / voice reply
            entry = self._own_entry(user, int(arg))
            if entry is None:
                return Reply(tr("Эта запись уже удалена или отменена."), edit_markup=[edit_row()])
            action, row = entry
            if kind == "ee":
                return Reply("", edit_markup=[[(tr("✏️ Изменить «{name}»", name=row['name'])[:60], f"em:{arg}"),
                                               (tr("🗑 Удалить"), f"er:{arg}")], [(tr("← Назад"), "ed")]])
            if kind == "er":
                deleted = self._delete_row(user, action, row, now)
                deleted.edit_markup = [edit_row()]
                return deleted
            q = (tr("Как правильно вместо «{x}»? Напиши, скажи голосом или пришли фото: например «450 г», «индейка» или «индейка 450 г». «удали» — убрать запись.", x=self._entry_label(row)))
            raise Ask(q, {"kind": "edit_entry", "action_id": action["id"], "question": q})
        if kind == "ix":  # remove an ingredient from the dish card
            ing = cooking.get_ingredient(self.conn, int(arg))
            if ing is None or ing["deleted_at"]:
                return Reply(tr("Этот ингредиент уже убран."))
            dish = cooking.get(self.conn, ing["dish_id"])
            if dish["status"] == "archived":
                return Reply(tr("Это блюдо уже удалено."))
            aid, n = cooking.delete_ingredient(self.conn, ing["id"], uid, now)
            card = self.dish_card(cooking.get(self.conn, dish["id"]))
            head = tr("✖ Убран «{name}».", name=ing['name']) + (tr(" ↻ Пересчитано порций: {n}.", n=n) if n else "")
            return Reply(head + "\n\n" + card.text, card.buttons, [aid])
        dish = cooking.get(self.conn, int(arg))
        if dish is None:
            return None
        if kind in ("dc", "dw", "dr", "dx", "dn") and dish["status"] == "archived":
            return Reply(tr("Это блюдо уже удалено."))
        if kind == "dc":
            return self.dish_card(dish)
        if kind == "dw":
            q = tr("Сколько весит готовое «{name}» (без посуды)? Напиши вес в граммах.", name=dish['name'])
            pending = {"kind": "need_final_weight", "dish_id": dish["id"], "question": q}
            buttons = []
            if dish["status"] == "cooking":
                buttons = [[(tr("Не знаю (≈ по ингредиентам)"), f"fe:{dish['id']}")]]
                pending["buttons"] = buttons
            raise Ask(q, pending, buttons)
        if kind == "dr":
            q = tr("Напиши новое название для «{name}» (или «отмена»).", name=dish['name'])
            raise Ask(q, {"kind": "dish_rename", "dish_id": dish["id"], "question": q})
        if kind == "dn":
            if dish["status"] != "done":
                return Reply(tr("Повторить можно только готовое блюдо."))
            return self._cook_again(user, dish, now)
        if kind == "dx":
            aid = cooking.archive(self.conn, dish["id"], uid)
            return Reply(tr("🗑 «{name}» удалено. Уже записанные порции в дневниках остались как были.", name=dish['name']),
                         [], [aid])
        if kind == "pd":
            if not pending or pending.get("kind") != "choose_dish" or dish["id"] not in pending["dish_ids"]:
                return Reply(tr("Этот вопрос уже неактуален."))
            qty = tuple(pending["qty"]) if pending.get("qty") else None
            repo.set_pending(self.conn, uid, None)

            async def portion() -> Reply:
                return self._portion(user, dish, qty, pending.get("day_offset", 0), now)
            return await self._then_rest(user, pending, portion, now)
        if kind == "jn":
            if dish["status"] != "cooking":
                return Reply(tr("Это блюдо уже не готовится."))
            aid = cooking.join(self.conn, uid, dish["id"])
            return Reply(tr("👥 Присоединился к «{name}».", name=dish['name']), [], [aid])
        if kind == "fe":
            repo.set_pending(self.conn, uid, None)
            return self._finish_dish(user, dish["id"], None, now)
        return None


def _ai_error_reply(e: AIError) -> Reply:
    if isinstance(e, BudgetExceeded):
        return Reply(tr("⚠️ Месячный лимит расходов на AI исчерпан. Ручные команды (/today, /week) работают."))
    if isinstance(e, RateLimited):
        return Reply(tr("⚠️ Слишком много запросов подряд. Подожди несколько минут."))
    log.warning("AI call failed: %s", e)
    return Reply(tr("⚠️ Не получилось распознать (ошибка AI-сервиса). Попробуй ещё раз чуть позже."))


_BARE_NUMBER = re.compile(r"\d{1,5}(?:[.,]\d{1,2})?")


def _bare_number(texts: list[str]) -> float | None:
    """The whole answer is just a number ("500"), typed without a unit."""
    text = " ".join(texts).strip()
    if not _BARE_NUMBER.fullmatch(text):
        return None
    value = float(text.replace(",", "."))
    return value if value > 0 else None


def _title(item: FoodItem) -> str:
    return " ".join(x for x in (item.brand, item.name, item.variant) if x)


def _piece_hint(item: FoodItem | None, texts: list[str]) -> str:
    """Where to look for a size word ("крупные", "XL"): item name/variant and the user's own text."""
    parts = [item.name, item.variant] if item else []
    return " ".join(x for x in (*parts, *texts) if x)


def _expired(pending: dict, now: datetime) -> bool:
    return bool(pending.get("created_at")) and now - parse_iso(pending["created_at"]) > PENDING_TTL


def _tz(s: Settings):
    from zoneinfo import ZoneInfo
    return ZoneInfo(s.timezone)
