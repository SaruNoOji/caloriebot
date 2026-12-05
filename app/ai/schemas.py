"""AI output schemas. The model only extracts data and intent; code does all math.

`strict_schema(Model)` converts a Pydantic model to an OpenAI strict JSON Schema
(all fields required, nullable via anyOf, additionalProperties=false).
"""

from __future__ import annotations

import copy
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Intent = Literal[
    "log_food",        # ate something -> personal diary
    "cook_start",      # starting to cook a new dish
    "cook_join",       # joining a dish the partner is cooking
    "cook_add",        # ingredient(s) for the active dish (or loss: "осталось 5 г масла в сковороде")
    "cook_finish",     # cooking done (+ final weight)
    "dish_final_weight",  # correcting the final weight of the last finished dish
    "dish_leftover_gone",  # leftovers eaten/thrown away -> archive dish
    "answer",          # answers the bot's pending question (quantity, choice)
    "correct",         # fixes a previous entry/ingredient
    "delete",          # remove a previous entry/ingredient
    "undo",            # undo the last action
    "show_today",
    "show_week",
    "show_yesterday",
    "set_goals",
    "set_day_start",
    "other",           # smalltalk / unsupported
    "unclear",         # cannot determine; ask `question`
]


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LabelNutrition(_M):
    basis: Literal["100g", "100ml", "serving"]
    serving_size: float | None = Field(description="Serving size if basis=serving")
    serving_unit: Literal["g", "ml"] | None
    kcal: float | None = Field(description="kcal exactly as printed; null if only kJ printed")
    kj: float | None = Field(description="kJ exactly as printed, if printed")
    protein: float | None
    fat: float | None
    carbs: float | None = Field(description="Total carbohydrates (not 'of which sugars')")


class FoodItem(_M):
    name: str = Field(description="Short name of the food in the bot language (see system prompt), e.g. 'греческий йогурт' / 'greek yogurt'")
    name_en: str = Field(description="Generic English name for USDA search, e.g. 'greek yogurt plain'")
    brand: str | None = Field(description="Manufacturer/brand if visible or stated")
    variant: str | None = Field(description="Variant: fat %, flavor, type")
    state: Literal["raw", "cooked", "na"]
    quantity: float | None = Field(description="Amount as stated by the user or read from the scale; null if unknown")
    unit: Literal["g", "kg", "ml", "l", "pcs"] | None
    piece_g: float | None = Field(
        default=None,
        description="Weight of ONE piece in grams if the user stated it ('2 яйца по 67 г' -> 67); "
                    "quantity stays the count with unit 'pcs'. Never multiply.")
    quantity_source: Literal["text", "scale", "package", "none"]
    scale_raw: str | None = Field(description="Scale display text verbatim incl. unit, e.g. '1,250 kg'; null if no readable scale")
    tare_g: float | None = Field(description="Container weight in grams if the user stated it")
    barcode: str | None = Field(description="Barcode digits if clearly readable")
    label: LabelNutrition | None = Field(description="Nutrition table values if a label is readable")
    is_cooked_dish: bool = Field(description="True if this refers to a dish cooked earlier (e.g. 'паста', 'вчерашняя курица')")
    is_loss: bool = Field(description="True for a known cooking loss, e.g. oil left in the pan")


class Correction(_M):
    target: Literal["replied", "last", "by_name"]
    target_name: str | None
    new_quantity: float | None
    new_unit: Literal["g", "kg", "ml", "l", "pcs"] | None
    new_scale_raw: str | None
    new_product: FoodItem | None = Field(description="If the product itself was wrong ('это была индейка')")


class FinalWeight(_M):
    quantity: float | None
    unit: Literal["g", "kg"] | None
    scale_raw: str | None
    tare_g: float | None = Field(description="Pot/container weight if stated")
    unknown: bool = Field(description="True if the user says the final weight is unknown")


class Goals(_M):
    kcal: float | None
    protein: float | None
    fat: float | None
    carbs: float | None


class AIResult(_M):
    intent: Intent
    items: list[FoodItem]
    dish_name: str | None = Field(description="Dish name for cook_start/cook_join/dish_leftover_gone or the dish referenced")
    final_weight: FinalWeight | None
    correction: Correction | None
    goals: Goals | None
    day_start_hour: int | None
    day_offset: Literal[0, -1] = Field(description="0 = today, -1 = yesterday (only if the user says so)")
    choice: int | None = Field(description="Number chosen by the user when answering a numbered question")
    question: str | None = Field(description="Short clarifying question in the bot language when intent=unclear")


class UsdaChoice(_M):
    fdc_id: int | None = Field(description="fdcId of the best matching candidate, or null if none fits")


class Estimate(_M):
    kcal: float
    protein: float
    fat: float
    carbs: float
    basis: Literal["g", "ml"]


def strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    schema = copy.deepcopy(model.model_json_schema())

    def fix(node: Any) -> None:
        if isinstance(node, dict):
            node.pop("title", None)
            node.pop("default", None)
            if node.get("type") == "object" and "properties" in node:
                node["additionalProperties"] = False
                node["required"] = list(node["properties"].keys())
            for v in node.values():
                fix(v)
        elif isinstance(node, list):
            for v in node:
                fix(v)

    fix(schema)
    return schema
