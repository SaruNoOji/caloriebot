"""Settings from environment / .env. Secrets are SecretStr and never logged."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from typing import Literal

from typing_extensions import Annotated


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore",
        hide_input_in_errors=True,  # a misplaced secret must not be echoed in a startup error
    )

    telegram_bot_token: SecretStr
    allowed_user_ids: Annotated[list[int], NoDecode]
    owner_id: int
    default_day_start_hour: int = Field(5, ge=0, le=12)

    ai_base_url: str = "https://api.openai.com/v1"
    ai_api_key: SecretStr
    ai_model: str = "gpt-6-luna"
    ai_reasoning_effort: str | None = "medium"  # eval 2026-11-28; empty -> not sent (providers without it)
    ai_price_in_per_m: float = 0.10
    ai_price_out_per_m: float = 0.50
    ai_transcribe_model: str = "gpt-transcribe"  # voice messages, /audio/transcriptions (PROJECT §8 2a)
    ai_transcribe_price_per_min: float = 0.0045
    ai_monthly_budget_usd: float = 3.0
    ai_timeout_seconds: float = 45.0
    ai_rate_limit_calls: int = 30
    ai_rate_limit_window_seconds: int = 600

    usda_api_key: SecretStr = SecretStr("DEMO_KEY")
    off_user_agent: str = "CalorieBot/0.1 (personal use)"
    http_timeout_seconds: float = 15.0

    timezone: str = "Europe/Riga"
    bot_language: Literal["ru", "en"] = "ru"  # one language per deployment: replies, buttons, product names
    data_dir: Path = Path("data")
    batch_window_seconds: float = 2.5
    backup_hour: int = Field(4, ge=0, le=23)
    backup_keep: int = Field(7, ge=1, le=60)
    backup_to_telegram: bool = True
    log_level: str = "INFO"

    @field_validator("allowed_user_ids", mode="before")
    @classmethod
    def _split_ids(cls, v: object) -> object:
        if isinstance(v, str):
            return [int(x) for x in v.replace(";", ",").split(",") if x.strip()]
        if isinstance(v, int):
            return [v]
        return v

    @field_validator("ai_reasoning_effort", mode="before")
    @classmethod
    def _empty_none(cls, v: object) -> object:
        return None if v in ("", "none_sent") else v

    @field_validator("ai_base_url")
    @classmethod
    def _https_only(cls, v: str) -> str:
        if not v.startswith("https://"):
            raise ValueError("AI_BASE_URL must start with https:// (the API key is sent with every request)")
        return v

    @model_validator(mode="after")
    def _owner_allowed(self) -> "Settings":
        if self.owner_id not in self.allowed_user_ids:
            raise ValueError("OWNER_ID must be one of ALLOWED_USER_IDS")
        return self

    @property
    def db_path(self) -> Path:
        return self.data_dir / "bot.db"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"
