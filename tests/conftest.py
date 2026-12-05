"""Shared fixtures: in-memory DB, settings, fake AI, item builders."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import httpx
import pytest

from app import repo
from app.ai.schemas import AIResult, Estimate, FinalWeight, FoodItem, LabelNutrition
from app.bot.router import Batch, Router
from app.config import Settings
from app.db import connect, migrate
from app.lookup.resolver import Resolver
from app.nutrition import Nutrients
from app.services import products
from app.services.products import ProductData

U1, U2 = 111, 222
NOW = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)  # 14:00 in Riga


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None, telegram_bot_token="test", allowed_user_ids=[U1, U2], owner_id=U1, ai_api_key="test-key",
        usda_api_key="usda-key", ai_monthly_budget_usd=1.0,
    )


@pytest.fixture
def conn():
    c = connect(":memory:")
    migrate(c)
    repo.ensure_user(c, U1, "A", 5)
    repo.ensure_user(c, U2, "B", 2)
    yield c
    c.close()


class FakeAI:
    """Stands in for AIClient: returns queued results, records calls."""

    def __init__(self) -> None:
        self.results: list[AIResult] = []
        self.usda_choice: int | None = None
        self.estimate_result = Estimate(kcal=250, protein=10, fat=10, carbs=30, basis="g")
        self.calls: list[tuple[str, Any]] = []
        self.transcripts: list[str | Exception] = []

    async def extract(self, context_lines, texts, images, user_id) -> AIResult:
        self.calls.append(("extract", context_lines))
        return self.results.pop(0)

    async def transcribe(self, audio, seconds, user_id) -> str:
        self.calls.append(("transcribe", (audio, seconds)))
        t = self.transcripts.pop(0)
        if isinstance(t, Exception):
            raise t
        return t

    async def choose_usda(self, description, candidates, user_id):
        self.calls.append(("choose_usda", candidates))
        return self.usda_choice

    async def estimate(self, description, user_id):
        self.calls.append(("estimate", description))
        return self.estimate_result


@pytest.fixture
async def http():
    async with httpx.AsyncClient() as client:
        yield client


@pytest.fixture
def ai() -> FakeAI:
    return FakeAI()


@pytest.fixture
def router(conn, settings, ai, http) -> Router:
    return Router(conn, settings, ai, Resolver(conn, http, settings, ai))


def item(name: str, **kw) -> FoodItem:
    base = dict(
        name=name, name_en=kw.pop("name_en", name), brand=None, variant=None, state="na", quantity=None, unit=None,
        quantity_source="none", scale_raw=None, tare_g=None, barcode=None, label=None, is_cooked_dish=False,
        is_loss=False,
    )
    if "quantity" in kw and "quantity_source" not in kw:
        kw["quantity_source"] = "text"
    base.update(kw)
    return FoodItem(**base)


def label(kcal, protein, fat, carbs, basis="100g", serving_size=None, serving_unit=None, kj=None) -> LabelNutrition:
    return LabelNutrition(basis=basis, serving_size=serving_size, serving_unit=serving_unit, kcal=kcal, kj=kj,
                          protein=protein, fat=fat, carbs=carbs)


def result(intent: str, items: list[FoodItem] | None = None, **kw) -> AIResult:
    base = dict(intent=intent, items=items or [], dish_name=None, final_weight=None, correction=None, goals=None,
                day_start_hour=None, day_offset=0, choice=None, question=None)
    base.update(kw)
    return AIResult(**base)


def final(grams: float | None = None, unknown: bool = False, tare: float | None = None) -> FinalWeight:
    return FinalWeight(quantity=grams, unit="g" if grams else None, scale_raw=None, tare_g=tare, unknown=unknown)


def seed(conn, name: str, kcal, p, f, c, basis="g", **kw) -> int:
    data = ProductData(name=name, per100=Nutrients(kcal, p, f, c), source=kw.pop("source", "usda"),
                       trust=kw.pop("trust", "external"), basis=basis, **kw)
    return products.create(conn, data, U1)


EMPTY = Batch([], [])
