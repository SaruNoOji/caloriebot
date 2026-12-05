"""aiogram wiring: allowlist, commands, buttons, inbox intake, callbacks."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Bot, Dispatcher, F
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, Message,
    ReplyKeyboardMarkup, TelegramObject,
)

from app import backup, repo
from app.ai.client import month_start
from app.bot import render
from app.bot.intake import Batcher
from app.bot.router import Batch, edit_row, Reply, Router
from app.config import Settings
from app.db import iso, parse_iso, utcnow
from app.i18n import tr, variants
from app.images import ImageTooLarge, prepare
from app.services import products

log = logging.getLogger(__name__)

BTN_TODAY, BTN_WEEK, BTN_DISHES, BTN_UNDO = "Сегодня", "Неделя", "Блюда", "↩️ Отменить последнее"
MAX_PHOTOS_PER_BATCH = 6
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_VOICE_SECONDS = 120
MAX_VOICE_BYTES = 5 * 1024 * 1024
MAX_VOICES_PER_BATCH = 3
STALE_INBOX = timedelta(hours=1)

def main_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=tr(BTN_TODAY)), KeyboardButton(text=tr(BTN_WEEK))],
                  [KeyboardButton(text=tr(BTN_DISHES)), KeyboardButton(text=tr(BTN_UNDO))]],
        resize_keyboard=True, is_persistent=True,
    )


@dataclass
class App:
    settings: Settings
    conn: sqlite3.Connection
    router: Router
    bot: Bot
    started_at: datetime = field(default_factory=utcnow)
    batcher: Batcher | None = None
    user_locks: dict[int, asyncio.Lock] = field(default_factory=dict)


class AllowlistMiddleware(BaseMiddleware):
    """Update-level: every update type is dropped unless it comes from an allowed user in a private chat."""

    def __init__(self, allowed: set[int]):
        self.allowed = allowed

    async def __call__(self, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
                       event: TelegramObject, data: dict[str, Any]) -> Any:
        user = data.get("event_from_user")
        chat = data.get("event_chat")
        if user is None or user.id not in self.allowed or (chat is not None and chat.type != "private"):
            log.info("ignored update from non-allowed user or non-private chat")
            return None
        return await handler(event, data)


def _rows(rows: list[list[tuple[str, str]]]) -> list[list[InlineKeyboardButton]]:
    return [[InlineKeyboardButton(text=t, callback_data=d) for t, d in row] for row in rows]


def _markup(reply: Reply) -> InlineKeyboardMarkup | None:
    rows = _rows(reply.buttons)
    if reply.editable:  # "✏️ Изменить" + "↩️ Отменить" (PROJECT §3.1a)
        rows += _rows([edit_row()])
    elif reply.undoable:
        rows.append([InlineKeyboardButton(text=tr("↩️ Отменить"), callback_data="u")])
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


async def send_reply(app: App, chat_id: int, reply: Reply) -> None:
    msg = await app.bot.send_message(chat_id, reply.text, reply_markup=_markup(reply))
    if reply.action_ids:
        async with app.router.lock:
            repo.attach_bot_message(app.conn, reply.action_ids, msg.message_id)


# ---------- batch processing ----------

async def process_user(app: App, user_id: int, chat_id: int) -> None:
    lock = app.user_locks.setdefault(user_id, asyncio.Lock())
    async with lock:
        async with app.router.lock:
            rows = repo.pending_inbox(app.conn, user_id)
        if not rows:
            return
        ids = [r["id"] for r in rows]
        try:
            texts = [r["text"] for r in rows if r["text"]]
            file_ids = [f for r in rows if r["photo_file_ids"] for f in json.loads(r["photo_file_ids"])]
            reply_to = next((r["reply_to_message_id"] for r in reversed(rows) if r["reply_to_message_id"]), None)
            images, barcode, skipped = [], None, 0
            for file_id in file_ids[:MAX_PHOTOS_PER_BATCH]:
                buf = io.BytesIO()
                await app.bot.download(file_id, destination=buf)
                try:
                    b64, code = await asyncio.to_thread(prepare, buf.getvalue())  # keep the event loop free
                except (ImageTooLarge, OSError, ValueError):
                    skipped += 1
                    continue
                finally:
                    del buf  # photos are never stored
                images.append(b64)
                barcode = barcode or code
            voices = []
            for r in [r for r in rows if r["voice_file_id"]][:MAX_VOICES_PER_BATCH]:
                buf = io.BytesIO()
                await app.bot.download(r["voice_file_id"], destination=buf)
                voices.append((buf.getvalue(), float(r["voice_seconds"] or 0)))  # in memory only
                del buf
            if skipped and not images and not texts and not voices:
                async with app.router.lock:
                    repo.mark_inbox(app.conn, ids, "failed", "unreadable image")
                await app.bot.send_message(chat_id, tr("⚠️ Не смог открыть изображение (слишком большое или битое)."))
                return
            batch = Batch(texts, images, barcode, reply_to, inbox_ids=ids, voices=voices)
            reply = await app.router.handle_batch(user_id, batch, utcnow())
            if len(file_ids) > MAX_PHOTOS_PER_BATCH:
                reply.text += tr("\n(учтены только первые {MAX_PHOTOS_PER_BATCH} фото)", MAX_PHOTOS_PER_BATCH=MAX_PHOTOS_PER_BATCH)
        except Exception as e:
            async with app.router.lock:
                repo.mark_inbox(app.conn, ids, "failed", type(e).__name__)
                repo.meta_set(app.conn, "last_error", f"{iso(utcnow())} {type(e).__name__}")
            await app.bot.send_message(chat_id, tr("⚠️ Внутренняя ошибка при обработке. Попробуй ещё раз."))
            raise
        async with app.router.lock:
            repo.mark_inbox(app.conn, ids, "done")
        await send_reply(app, chat_id, reply)


async def recover_inbox(app: App) -> None:
    """After a restart: drop stale messages, reprocess recent unprocessed ones."""
    now = utcnow()
    async with app.router.lock:
        rows = repo.pending_inbox(app.conn)
        stale = [r["id"] for r in rows if parse_iso(r["received_at"]) < now - STALE_INBOX]
        repo.mark_inbox(app.conn, stale, "failed", "stale after restart")
        fresh = {(r["user_id"], r["chat_id"]) for r in rows if r["id"] not in stale}
    for user_id, chat_id in fresh:
        app.batcher.touch(user_id, chat_id)


# ---------- dispatcher ----------

def build_dispatcher(app: App) -> Dispatcher:
    dp = Dispatcher()
    dp.update.outer_middleware(AllowlistMiddleware(set(app.settings.allowed_user_ids)))
    s, router, conn = app.settings, app.router, app.conn

    async def user_row(m: Message | CallbackQuery) -> sqlite3.Row:
        async with router.lock:
            return repo.ensure_user(conn, m.from_user.id, m.from_user.first_name or "", s.default_day_start_hour)

    async def answer(m: Message, reply: Reply) -> None:
        await send_reply(app, m.chat.id, reply)

    @dp.message(CommandStart())
    @dp.message(Command("help"))
    async def start(m: Message) -> None:
        await user_row(m)
        await m.answer(tr("Привет! Я считаю калории и БЖУ.\n\n") + tr(render.HELP), reply_markup=main_keyboard())

    @dp.message(Command("today"))
    @dp.message(F.text.in_(variants(BTN_TODAY)))
    async def today(m: Message) -> None:
        user = await user_row(m)
        async with router.lock:
            reply = router.today_reply(user, utcnow(), 0)
        await answer(m, reply)

    @dp.message(Command("week"))
    @dp.message(F.text.in_(variants(BTN_WEEK)))
    async def week(m: Message) -> None:
        user = await user_row(m)
        async with router.lock:
            reply = router.week_reply(user, utcnow())
        await answer(m, reply)

    @dp.message(Command("day"))
    async def day(m: Message, command: CommandObject) -> None:
        user = await user_row(m)
        arg = (command.args or "").strip().lower()
        async with router.lock:
            if arg in ("", "сегодня", "today"):
                reply = router.today_reply(user, utcnow(), 0)
            elif arg in ("вчера", "yesterday"):
                reply = router.today_reply(user, utcnow(), -1)
            else:
                try:
                    reply = router.day_reply(user, date.fromisoformat(arg))
                except ValueError:
                    reply = Reply(tr("Формат: /day 2026-11-27 или /day вчера"))
        await answer(m, reply)

    @dp.message(Command("dishes"))
    @dp.message(F.text.in_(variants(BTN_DISHES)))
    async def dishes(m: Message) -> None:
        await user_row(m)
        reply = await router.command(m.from_user.id, lambda u: router.dishes_reply(utcnow()))
        await answer(m, reply)

    @dp.message(Command("products"))
    async def products_cmd(m: Message) -> None:
        await user_row(m)
        async with router.lock:
            rows = products.recent(conn, 20)
        if not rows:
            await m.answer(tr("База продуктов пока пуста."))
            return
        lines = [tr("• {x} — на 100 {x2}: {x3} · {x4}", x=' '.join(x for x in (r['brand'], r['name'], r['variant']) if x), x2=tr('мл') if r['basis'] == 'ml' else tr('г'), x3=render.macros(products.per100_of(r), r['trust'] == 'approximate'), x4=render.product_source(r)) for r in rows]
        await m.answer(tr("Последние продукты:\n") + "\n".join(lines))

    @dp.message(Command("goals"))
    async def goals(m: Message, command: CommandObject) -> None:
        user = await user_row(m)
        try:
            vals = [float(x.replace(",", ".")) for x in (command.args or "").split()]
        except ValueError:
            vals = []
        if not 1 <= len(vals) <= 4:
            await m.answer(tr("Формат: /goals ккал [белки жиры углеводы], например /goals 2000 130 70 220"))
            return
        vals += [None] * (4 - len(vals))
        reply = await router.command(m.from_user.id, lambda u: router.set_goals(u, *vals))
        await answer(m, reply)

    @dp.message(Command("daystart"))
    async def daystart(m: Message, command: CommandObject) -> None:
        await user_row(m)
        arg = (command.args or "").strip()
        hour = int(arg) if arg.isascii() and arg.isdigit() else None
        reply = await router.command(m.from_user.id, lambda u: router.set_day_start(u, hour))
        await answer(m, reply)

    @dp.message(F.text.in_(variants(BTN_UNDO)))
    async def undo_last(m: Message) -> None:
        await user_row(m)
        reply = await router.command(m.from_user.id, lambda u: router.undo_last(u, utcnow()))
        await m.answer(reply.text)

    @dp.message(Command("status"))
    async def status(m: Message) -> None:
        if m.from_user.id != s.owner_id:
            return
        now = utcnow()
        async with router.lock:
            spent = repo.ai_cost_since(conn, month_start(now))
            last_backup = repo.meta_get(conn, "last_backup_at") or tr("ещё не было")
            last_error = repo.meta_get(conn, "last_error") or tr("нет")
            failed = conn.execute("SELECT COUNT(*) FROM inbox WHERE status = 'failed'").fetchone()[0]
        uptime = now - app.started_at
        await m.answer(
            tr("⚙️ Работает {days} д {x} ч\nAI: {ai_model}, расход за месяц ${spent:.3f} из ${ai_monthly_budget_usd:.2f}\nПоследний бэкап: {last_backup}\nПоследняя ошибка: {last_error}\nНеобработанных сообщений: {failed}", days=uptime.days, x=uptime.seconds // 3600, ai_model=s.ai_model, spent=spent, ai_monthly_budget_usd=s.ai_monthly_budget_usd, last_backup=last_backup, last_error=last_error, failed=failed)
        )

    @dp.message(Command("backup"))
    async def backup_cmd(m: Message) -> None:
        if m.from_user.id != s.owner_id:
            return
        await backup.run_backup(app)

    @dp.message(F.text | F.photo | F.document | F.voice)
    async def intake(m: Message) -> None:
        await user_row(m)
        if m.text and m.text.startswith("/"):
            await m.answer(tr("Неизвестная команда. /help"))
            return
        file_ids: list[str] = []
        if m.photo:
            file_ids.append(m.photo[-1].file_id)
        elif m.document:
            if not (m.document.mime_type or "").startswith("image/") or (m.document.file_size or 0) > MAX_IMAGE_BYTES:
                await m.answer(tr("Принимаю только фото и изображения."))
                return
            file_ids.append(m.document.file_id)
        voice_id = voice_seconds = None
        if m.voice:
            if m.voice.duration > MAX_VOICE_SECONDS or (m.voice.file_size or 0) > MAX_VOICE_BYTES:
                await m.answer(tr("Голосовое длиннее {x} мин — запиши короче или по частям.", x=MAX_VOICE_SECONDS // 60))
                return
            voice_id, voice_seconds = m.voice.file_id, m.voice.duration
        text = m.text or m.caption
        async with router.lock:
            inserted = repo.insert_inbox(
                conn, chat_id=m.chat.id, message_id=m.message_id, user_id=m.from_user.id,
                media_group_id=m.media_group_id, text=text, photo_file_ids=file_ids,
                reply_to_message_id=m.reply_to_message.message_id if m.reply_to_message else None,
                voice_file_id=voice_id, voice_seconds=voice_seconds,
            )
        if inserted:
            app.batcher.touch(m.from_user.id, m.chat.id)

    @dp.message()
    async def other(m: Message) -> None:
        await m.answer(tr("Понимаю текст, фото и голосовые."))

    @dp.callback_query()
    async def callback(c: CallbackQuery) -> None:
        try:
            await c.answer()  # immediately: Telegram rejects answers to queries older than ~15 s
        except Exception:
            pass
        if c.message is None or not c.data:
            return
        await user_row(c)
        reply = await router.on_callback(c.from_user.id, c.data, c.message.message_id, utcnow())
        # one-shot buttons lose their keyboard; the /dishes list ("dc") stays clickable
        if c.data == "u" or c.data.split(":")[0] in ("est", "pd", "jn", "fe", "dw", "dr", "dx", "ix", "cj", "cd"):
            try:
                await c.message.edit_reply_markup(reply_markup=None)  # no double presses
            except Exception:
                pass
        if reply is not None and reply.edit_markup is not None:  # "✏️ Изменить" menu lives on the same message
            try:
                await c.message.edit_reply_markup(
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=_rows(reply.edit_markup)))
            except Exception:
                pass
        if reply is not None and reply.text:
            await send_reply(app, c.message.chat.id, reply)

    return dp
