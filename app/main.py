"""Entry point: python -m app.main"""

from __future__ import annotations

import asyncio
import logging
import os

import httpx
from aiogram import Bot
from aiogram.types import BotCommand

from app import repo
from app.ai.client import AIClient
from app.backup import backup_loop
from app.bot.handlers import App, build_dispatcher, process_user, recover_inbox
from app.bot.intake import Batcher
from app.bot.router import Router
from app.config import Settings
from app.i18n import set_language, tr
from app.db import connect, migrate
from app.lookup.resolver import Resolver

COMMANDS = [  # descriptions are tr() keys
    ("today", "Сегодня"),
    ("week", "Неделя"),
    ("dishes", "Блюда и остатки"),
    ("products", "Последние продукты"),
    ("goals", "Цели: /goals 2000 130 70 220"),
    ("daystart", "Начало дня: /daystart 5"),
    ("help", "Помощь"),
]


async def main() -> None:
    os.umask(0o077)  # DB, WAL and backups readable only by the bot user
    settings = Settings()
    set_language(settings.bot_language)
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO logs contain full URLs (USDA key)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    conn = connect(settings.db_path)
    version = migrate(conn)
    for uid in settings.allowed_user_ids:
        repo.ensure_user(conn, uid, "", settings.default_day_start_hour)
    logging.info("database ready (schema v%s), %d allowed users", version, len(settings.allowed_user_ids))

    async with httpx.AsyncClient(timeout=settings.http_timeout_seconds) as http:
        ai = AIClient(settings, conn, http)
        router = Router(conn, settings, ai, Resolver(conn, http, settings, ai))
        bot = Bot(settings.telegram_bot_token.get_secret_value())
        app = App(settings=settings, conn=conn, router=router, bot=bot)
        app.batcher = Batcher(settings.batch_window_seconds, lambda u, c: process_user(app, u, c))
        dp = build_dispatcher(app)
        backups: asyncio.Task | None = None
        try:
            await bot.set_my_commands([BotCommand(command=c, description=tr(d)) for c, d in COMMANDS])
            await recover_inbox(app)
            backups = asyncio.create_task(backup_loop(app))
            await dp.start_polling(bot, allowed_updates=["message", "callback_query"])
        finally:
            if backups:
                backups.cancel()
            await app.batcher.drain()
            await bot.session.close()
            conn.close()


if __name__ == "__main__":
    asyncio.run(main())
