"""Single OpenAI-compatible chat-completions client with budget, rate limit and validation.

Works with OpenAI (default), OpenRouter or any OpenAI-compatible endpoint via .env.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from app import repo
from app.ai import prompts
from app.ai.schemas import AIResult, Estimate, UsdaChoice, strict_schema
from app.config import Settings
from app.db import utcnow

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)

MAX_OUTPUT_TOKENS = 4000


class AIError(Exception):
    """AI call failed (network, provider error, invalid output). Message is safe to log."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status  # HTTP status from the provider, if any


def _error_code(r: httpx.Response) -> str | None:
    """The provider's short error code (e.g. 'model_not_found'); the message may echo request details."""
    try:
        code = (r.json().get("error") or {}).get("code")
    except (ValueError, AttributeError):
        return None
    return code if isinstance(code, str) and re.fullmatch(r"[a-z0-9_]{1,40}", code) else None


class BudgetExceeded(AIError):
    pass


class RateLimited(AIError):
    pass


def month_start(now: datetime) -> datetime:
    return now.astimezone(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


class AIClient:
    def __init__(self, settings: Settings, conn: sqlite3.Connection, http: httpx.AsyncClient):
        self.s = settings
        self.conn = conn
        self.http = http

    # ---------- guards ----------

    def _check_limits(self, user_id: int | None) -> None:
        now = utcnow()
        spent = repo.ai_cost_since(self.conn, month_start(now))
        if spent >= self.s.ai_monthly_budget_usd:
            raise BudgetExceeded(f"monthly AI budget reached (${spent:.2f})")
        if user_id is not None:
            since = now - timedelta(seconds=self.s.ai_rate_limit_window_seconds)
            if repo.ai_calls_since(self.conn, user_id, since) >= self.s.ai_rate_limit_calls:
                raise RateLimited("too many AI requests, try again later")

    def _cost(self, usage: dict) -> tuple[int, int, float]:
        # No usage reported -> assume a conservative amount so the budget still counts the call.
        tin = int(usage.get("prompt_tokens") or 0) or 6000
        tout = int(usage.get("completion_tokens") or 0) or MAX_OUTPUT_TOKENS
        cost = tin / 1e6 * self.s.ai_price_in_per_m + tout / 1e6 * self.s.ai_price_out_per_m
        return tin, tout, cost

    # ---------- HTTP ----------

    async def _post(self, body: dict | None = None, path: str = "/chat/completions", **request) -> dict:
        """POST JSON `body` (chat) or multipart `request` (files=, data=; transcription)."""
        url = self.s.ai_base_url.rstrip("/") + path
        headers = {"Authorization": f"Bearer {self.s.ai_api_key.get_secret_value()}"}
        if body is not None:
            request["json"] = body
        last_error, status = "unknown error", None
        for attempt in range(2):  # one retry for transient errors
            try:
                r = await self.http.post(url, headers=headers, timeout=self.s.ai_timeout_seconds, **request)
            except httpx.TimeoutException:
                last_error = "AI timeout"
            except httpx.HTTPError as e:
                last_error = f"AI network error: {type(e).__name__}"
            else:
                if r.status_code == 200:
                    try:
                        return r.json()
                    except ValueError:
                        raise AIError("AI returned non-JSON response") from None
                status, code = r.status_code, _error_code(r)
                last_error = f"AI HTTP {status}" + (f" ({code})" if code else "")  # body itself not logged
                if r.status_code != 429 and r.status_code < 500:
                    break
            if attempt == 0:
                await asyncio.sleep(2)
        raise AIError(last_error, status)

    async def structured(
        self, model_cls: type[T], messages: list[dict], purpose: str, user_id: int | None
    ) -> T:
        self._check_limits(user_id)
        body: dict = {
            "model": self.s.ai_model,
            "messages": messages,
            "max_completion_tokens": MAX_OUTPUT_TOKENS,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": model_cls.__name__, "strict": True, "schema": strict_schema(model_cls)},
            },
        }
        if self.s.ai_reasoning_effort:
            body["reasoning_effort"] = self.s.ai_reasoning_effort

        for attempt in range(2):  # one retry on invalid output
            try:
                data = await self._post(body)
            except AIError:
                repo.record_ai_usage(self.conn, user_id, self.s.ai_model, purpose, 0, 0, 0.0, False)
                raise
            tin, tout, cost = self._cost(data.get("usage") or {})
            choice = (data.get("choices") or [{}])[0]
            message = choice.get("message") or {}
            content = message.get("content")
            if choice.get("finish_reason") == "length":  # retrying would just pay again
                repo.record_ai_usage(self.conn, user_id, self.s.ai_model, purpose, tin, tout, cost, False)
                raise AIError("AI output truncated (token limit); lower reasoning effort")
            try:
                if message.get("refusal") or not content:
                    raise AIError("AI returned no content")
                result = model_cls.model_validate_json(content)
            except (ValidationError, AIError) as e:
                repo.record_ai_usage(self.conn, user_id, self.s.ai_model, purpose, tin, tout, cost, False)
                log.warning("AI output invalid (%s, attempt %d): %s", purpose, attempt + 1, str(e)[:300])
                if attempt == 1:
                    raise AIError("AI output failed validation") from None
                body["messages"] = messages + [
                    {"role": "assistant", "content": content or ""},
                    {"role": "user", "content": f"Your output failed validation: {str(e)[:500]}. Return valid JSON."},
                ]
                continue
            repo.record_ai_usage(self.conn, user_id, self.s.ai_model, purpose, tin, tout, cost, True)
            return result
        raise AIError("unreachable")

    # ---------- tasks ----------

    async def extract(
        self, context_lines: list[str], texts: list[str], images_jpeg_b64: list[str], user_id: int | None
    ) -> AIResult:
        content: list[dict] = [{"type": "text", "text": prompts.context_block(context_lines)}]
        for t in texts:
            content.append({"type": "text", "text": f"USER MESSAGE: {t}"})
        for img in images_jpeg_b64:
            content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img}", "detail": "high"}})
        messages = [
            {"role": "system", "content": prompts.extract_system()},
            {"role": "user", "content": content},
        ]
        return await self.structured(AIResult, messages, "extract", user_id)

    async def transcribe(self, audio: bytes, seconds: float, user_id: int | None) -> str:
        """Voice message (Telegram OGG/Opus) -> text. Only the audio is sent; it is never stored."""
        self._check_limits(user_id)
        cost = max(seconds, 1) / 60 * self.s.ai_transcribe_price_per_min
        try:
            data = await self._post(
                path="/audio/transcriptions",
                files={"file": ("voice.ogg", audio, "audio/ogg")},
                data={"model": self.s.ai_transcribe_model, "prompt": prompts.transcribe_hint()},
            )
        except AIError:
            repo.record_ai_usage(self.conn, user_id, self.s.ai_transcribe_model, "transcribe", 0, 0, 0.0, False)
            raise
        text = data.get("text")
        ok = isinstance(text, str)
        repo.record_ai_usage(self.conn, user_id, self.s.ai_transcribe_model, "transcribe", 0, 0, cost, ok)
        if not ok:
            raise AIError("transcription returned no text")
        return " ".join(text.split())

    async def choose_usda(self, description: str, candidates: list[tuple[int, str]], user_id: int | None) -> int | None:
        listing = "\n".join(f"{fid}: {desc}" for fid, desc in candidates)
        messages = [
            {"role": "system", "content": prompts.USDA_CHOICE_SYSTEM},
            {"role": "user", "content": f"Food: {description}\nCandidates:\n{listing}"},
        ]
        choice = await self.structured(UsdaChoice, messages, "usda_choice", user_id)
        valid = {fid for fid, _ in candidates}
        return choice.fdc_id if choice.fdc_id in valid else None

    async def estimate(self, description: str, user_id: int | None) -> Estimate:
        messages = [
            {"role": "system", "content": prompts.ESTIMATE_SYSTEM},
            {"role": "user", "content": json.dumps({"food": description}, ensure_ascii=False)},
        ]
        return await self.structured(Estimate, messages, "estimate", user_id)
