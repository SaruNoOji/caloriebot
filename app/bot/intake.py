"""Groups a user's consecutive messages (album, photo + text) into one batch.

Every message is first stored in `inbox` (dedupe by chat_id+message_id), so a restart
can reprocess what was received but not handled.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable

log = logging.getLogger(__name__)


class Batcher:
    def __init__(self, window_seconds: float, process: Callable[[int, int], Awaitable[None]]):
        self.window = window_seconds
        self.process = process  # process(user_id, chat_id): handles all pending inbox rows of the user
        self._timers: dict[int, asyncio.Task] = {}
        self._running: set[asyncio.Task] = set()

    def touch(self, user_id: int, chat_id: int) -> None:
        """(Re)start the quiet-period timer for this user."""
        old = self._timers.pop(user_id, None)
        if old is not None and not old.done():
            old.cancel()
        self._timers[user_id] = asyncio.create_task(self._wait(user_id, chat_id))

    async def _wait(self, user_id: int, chat_id: int) -> None:
        try:
            await asyncio.sleep(self.window)
        except asyncio.CancelledError:
            return
        self._timers.pop(user_id, None)
        # run in a separate task so a new timer can never cancel processing in progress
        task = asyncio.create_task(self._safe_process(user_id, chat_id))
        self._running.add(task)
        task.add_done_callback(self._running.discard)

    async def _safe_process(self, user_id: int, chat_id: int) -> None:
        try:
            await self.process(user_id, chat_id)
        except Exception:
            log.exception("batch processing failed")

    async def drain(self) -> None:
        """Wait for timers and processing (used in tests and on shutdown)."""
        while self._timers or self._running:
            await asyncio.gather(*self._timers.values(), *self._running, return_exceptions=True)
