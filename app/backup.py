"""Daily SQLite backup: online backup API -> gzip -> keep N locally + send to the owner in Telegram."""

from __future__ import annotations

import asyncio
import gzip
import logging
import shutil
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from app import repo
from app.db import iso, utcnow
from app.i18n import tr

if TYPE_CHECKING:
    from app.bot.handlers import App

log = logging.getLogger(__name__)


def make_backup(conn: sqlite3.Connection, backup_dir: Path, keep: int, now: datetime) -> Path:
    """Consistent copy of the live DB (works with WAL), gzipped; old copies rotated."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    for leftover in backup_dir.glob("bot-*.db"):  # uncompressed copy from an interrupted run
        leftover.unlink()
    stamp = now.strftime("%Y%m%d-%H%M%S")
    raw = backup_dir / f"bot-{stamp}.db"
    dest = sqlite3.connect(str(raw))
    try:
        conn.backup(dest)
    finally:
        dest.close()
    check = sqlite3.connect(str(raw))
    try:
        if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("backup integrity check failed")
    finally:
        check.close()
    gz = raw.with_suffix(".db.gz")
    with open(raw, "rb") as src, gzip.open(gz, "wb") as dst:
        shutil.copyfileobj(src, dst)
    raw.unlink()
    for old in sorted(backup_dir.glob("bot-*.db.gz"))[:-keep]:
        old.unlink()
    return gz


async def run_backup(app: "App") -> Path | None:
    s = app.settings
    try:
        async with app.router.lock:
            path = make_backup(app.conn, s.backup_dir, s.backup_keep, utcnow())
            repo.meta_set(app.conn, "last_backup_at", iso(utcnow()))
        if s.backup_to_telegram:
            from aiogram.types import FSInputFile
            await app.bot.send_document(s.owner_id, FSInputFile(path), caption=tr("💾 Бэкап CalorieBot {name}", name=path.name))
        return path
    except Exception as e:
        log.exception("backup failed")
        async with app.router.lock:
            repo.meta_set(app.conn, "last_error", f"{iso(utcnow())} backup: {type(e).__name__}")
        try:
            await app.bot.send_message(s.owner_id, tr("⚠️ Бэкап не удался: {name}. Проверь логи.", name=type(e).__name__))
        except Exception:
            log.exception("could not notify owner")
        return None


def seconds_until(hour: int, tz: str, now: datetime) -> float:
    local = now.astimezone(ZoneInfo(tz))
    target = local.replace(hour=hour, minute=0, second=0, microsecond=0)
    if target <= local:
        target += timedelta(days=1)
    return (target - local).total_seconds()


async def backup_loop(app: "App") -> None:
    while True:
        await asyncio.sleep(seconds_until(app.settings.backup_hour, app.settings.timezone, utcnow()))
        await run_backup(app)
