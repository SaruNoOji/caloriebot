"""Backup, migrations, message batching, image preparation."""

from __future__ import annotations

import asyncio
import base64
import gzip
import io
import sqlite3
from datetime import datetime, timedelta, timezone

from PIL import Image

from app.backup import make_backup, seconds_until
from app.bot.intake import Batcher
from app.db import connect, migrate
from app.images import prepare_jpeg_b64
from tests.conftest import U1, seed


def test_migrations_idempotent(tmp_path):
    c = connect(tmp_path / "x.db")
    assert migrate(c) == 2
    assert migrate(c) == 2
    assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    c.close()


def test_backup_is_restorable_and_rotated(tmp_path):
    db = connect(tmp_path / "bot.db")
    migrate(db)
    db.execute("INSERT INTO users (telegram_id, name) VALUES (?, ?)", (U1, "A"))
    seed(db, "банан", 89, 1.1, 0.3, 22.8)
    base = datetime(2026, 11, 27, 3, 0, tzinfo=timezone.utc)
    paths = [make_backup(db, tmp_path / "backups", 3, base + timedelta(days=i)) for i in range(5)]
    left = sorted(p.name for p in (tmp_path / "backups").glob("*.gz"))
    assert left == sorted(p.name for p in paths[-3:])
    restored = tmp_path / "restored.db"
    restored.write_bytes(gzip.decompress(paths[-1].read_bytes()))
    r = sqlite3.connect(restored)
    assert r.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert r.execute("SELECT name FROM products").fetchone()[0] == "банан"
    r.close()
    db.close()


def test_seconds_until_next_backup():
    now = datetime(2026, 11, 27, 1, 30, tzinfo=timezone.utc)  # 03:30 Riga
    assert seconds_until(4, "Europe/Riga", now) == 30 * 60
    later = datetime(2026, 11, 27, 3, 0, tzinfo=timezone.utc)  # 05:00 Riga -> tomorrow 04:00
    assert seconds_until(4, "Europe/Riga", later) == 23 * 3600


async def test_batcher_groups_burst_into_one_run():
    calls = []

    async def process(user_id, chat_id):
        calls.append((user_id, chat_id))

    b = Batcher(0.05, process)
    for _ in range(3):
        b.touch(U1, 1)
        await asyncio.sleep(0.01)
    b.touch(222, 2)
    await asyncio.sleep(0.1)
    await b.drain()
    assert sorted(calls) == [(U1, 1), (222, 2)]


async def test_batcher_new_message_does_not_cancel_running_processing():
    started, finished = asyncio.Event(), []

    async def process(user_id, chat_id):
        started.set()
        await asyncio.sleep(0.05)
        finished.append(user_id)

    b = Batcher(0.01, process)
    b.touch(U1, 1)
    await started.wait()
    b.touch(U1, 1)  # arrives while processing
    await asyncio.sleep(0.02)
    await b.drain()
    assert finished == [U1, U1]


def test_huge_image_rejected_before_decoding():
    import pytest
    from app.images import ImageTooLarge, prepare
    buf = io.BytesIO()
    Image.new("L", (6000, 5000)).save(buf, format="PNG")  # 30 MP
    with pytest.raises(ImageTooLarge):
        prepare(buf.getvalue())


def _barcode_png(text: str, fmt: str) -> bytes:
    import zxingcpp
    symbol = zxingcpp.create_barcode(text, getattr(zxingcpp.BarcodeFormat, fmt))
    img = Image.fromarray(symbol.to_image(scale=4)).convert("RGB")
    canvas = Image.new("RGB", (img.width + 80, img.height + 80), "white")  # quiet zone
    canvas.paste(img, (40, 40))
    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()


def test_barcode_ean13_found_upce_ignored():
    # Regression: on a real label a 1-px stripe of an EAN-13 was decoded as UPC-E (another product).
    from app.images import find_barcode
    assert find_barcode(_barcode_png("4752050999846", "EAN13")) == "4752050999846"
    assert find_barcode(_barcode_png("01234565", "UPCE")) is None


def test_prepare_image_strips_exif_and_downscales():
    img = Image.new("RGB", (4000, 3000), "white")
    exif = Image.Exif()
    exif[0x010F] = "PhoneMaker"
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    out = Image.open(io.BytesIO(base64.b64decode(prepare_jpeg_b64(buf.getvalue()))))
    assert max(out.size) == 2048
    assert not out.getexif()
