"""Compact message formatting (texts via app.i18n.tr). Rounding happens only here."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from app.i18n import tr
from app.nutrition import Nutrients

SOURCE_LABEL = {"label": "этикетка", "off": "OFF", "usda": "USDA", "manual": "вручную", "estimate": "≈ оценка"}
WEEKDAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]


def num(x: float, digits: int = 1) -> str:
    v = round(x, digits)
    if digits == 0 or v == int(v):
        return str(int(round(v)))
    return f"{v:.{digits}f}"


def macros(n: Nutrients, approx: bool = False) -> str:
    a = "≈" if approx else ""
    return tr("{a}{x} ккал · Б {x2} Ж {x3} У {x4}", a=a, x=num(n.kcal, 0), x2=num(n.protein), x3=num(n.fat), x4=num(n.carbs))


def amount(value: float, unit: str) -> str:
    return f"{num(value, 0 if value >= 10 else 1)} {tr('г') if unit == 'g' else tr('мл')}"


def product_source(row: sqlite3.Row) -> str:
    return tr(SOURCE_LABEL.get(row["source"], row["source"]))


def food_line(name: str, value: float, unit: str, n: Nutrients, approx: bool, source: str | None) -> str:
    tail = f" · {source}" if source else ""
    return f"{name} {amount(value, unit)} — {macros(n, approx)}{tail}"


def day_summary(total: Nutrients, user: sqlite3.Row, label: str | None = None) -> str:
    label = tr("Сегодня") if label is None else label
    goal = user["goal_kcal"]
    if goal:
        line = tr("{label}: {x} / {x2} ккал (осталось {x3})", label=label, x=num(total.kcal, 0), x2=num(goal, 0), x3=num(goal - total.kcal, 0))
    else:
        line = tr("{label}: {x} ккал", label=label, x=num(total.kcal, 0))
    parts = []
    for name, eaten, g in ((tr("Б"), total.protein, user["goal_protein"]), (tr("Ж"), total.fat, user["goal_fat"]),
                           (tr("У"), total.carbs, user["goal_carbs"])):
        parts.append(f"{name} {num(eaten, 0)}" + (f"/{num(g, 0)}" if g else ""))
    return line + "\n" + " · ".join(parts)


def day_report(rows: list[sqlite3.Row], total: Nutrients, user: sqlite3.Row, day: date, title: str) -> str:
    lines = [f"📅 {title} ({day.strftime('%d.%m')})"]
    if not rows:
        lines.append(tr("Записей нет."))
    for r in rows:
        approx = "≈" if r["approximate"] else ""
        lines.append(tr("• {name} {x} — {approx}{x2} ккал", name=r['name'], x=amount(r['amount'], r['unit']), approx=approx, x2=num(r['kcal'], 0)))
    lines.append("")
    lines.append(day_summary(total, user, tr("Итого")))
    return "\n".join(lines)


def week_report(days: dict[date, Nutrients], last_day: date, avg: Nutrients | None, user: sqlite3.Row) -> str:
    lines = [tr("📊 Последние 7 дней")]
    for i in range(6, -1, -1):
        d = last_day - timedelta(days=i)
        n = days.get(d)
        val = tr("{x} ккал · Б {x2} Ж {x3} У {x4}", x=num(n.kcal, 0), x2=num(n.protein, 0), x3=num(n.fat, 0), x4=num(n.carbs, 0)) if n else "—"
        lines.append(f"{tr(WEEKDAYS[d.weekday()])} {d.strftime('%d.%m')}: {val}")
    if avg:
        lines.append("")
        lines.append(tr("Среднее (дни с записями): {x}", x=macros(avg)))
        if user["goal_kcal"]:
            lines.append(tr("Цель: {x} ккал", x=num(user['goal_kcal'], 0)))
    return "\n".join(lines)


def dish_header(dish: sqlite3.Row, n_ingredients: int) -> str:
    return tr("🍳 {name} ({n_ingredients} ингр.)", name=dish['name'], n_ingredients=n_ingredients)


def dish_composition(dish: sqlite3.Row, ingredients: list[sqlite3.Row], total: Nutrients) -> str:
    lines = [f"🍳 {dish['name']}"]
    for r in ingredients:
        sign = "−" if r["amount"] < 0 else ""
        approx = "≈" if r["approximate"] else ""
        lines.append(tr("• {sign}{name} {x} — {approx}{x2} ккал", sign=sign, name=r['name'], x=amount(abs(r['amount']), r['unit']), approx=approx, x2=num(r['kcal'], 0)))
    lines.append(tr("Сумма: {x}", x=macros(total)))
    return "\n".join(lines)


def dish_done(dish: sqlite3.Row, per100: Nutrients, total: Nutrients) -> str:
    est = dish["final_weight_kind"] == "estimated"
    weight = tr("{x}{x2} г", x='≈' if est else '', x2=num(dish['final_weight_g'], 0))
    if est:
        weight += tr(" (вес не измерен — оценка по сырым ингредиентам)")
    raw = tr("\nСырые ингредиенты: {x} г", x=num(dish['raw_weight_g'], 0)) if dish["raw_weight_g"] else ""
    return (tr("✅ «{name}» готово\nИтоговый вес: {weight}{raw}\nВсего: {x}\nНа 100 г: {x2}", name=dish['name'], weight=weight, raw=raw, x=macros(total), x2=macros(per100, est)))


def dish_card(dish: sqlite3.Row, ingredients: list[sqlite3.Row], total: Nutrients,
              per100: Nutrients | None, left: float | None) -> str:
    cooking = dish["status"] == "cooking"
    lines = [f"{'🍳' if cooking else '🍲'} {dish['name']} — {tr('готовится') if cooking else tr('готово')}"]
    for r in ingredients:
        sign = "−" if r["amount"] < 0 else ""
        approx = "≈" if r["approximate"] else ""
        lines.append(tr("• {sign}{name} {x} — {approx}{x2} ккал", sign=sign, name=r['name'], x=amount(abs(r['amount']), r['unit']), approx=approx, x2=num(r['kcal'], 0)))
    if not ingredients:
        lines.append(tr("Ингредиентов пока нет."))
    lines.append(tr("Сумма: {x}", x=macros(total)))
    if per100 is not None:
        est = dish["final_weight_kind"] == "estimated"
        lines.append(tr("Итоговый вес: {x}{x2} г", x='≈' if est else '', x2=num(dish['final_weight_g'], 0))
                     + (tr(" (не измерен)") if est else ""))
        lines.append(tr("На 100 г: {x}", x=macros(per100, est)))
        if left is not None:
            lines.append(tr("Осталось: {x} г", x=num(max(left, 0), 0)))
    if len(ingredients) > 8:
        lines.append(tr("(кнопками можно убрать первые 8 ингредиентов)"))
    lines.append(tr("Изменить вес ингредиента — ответь на его сообщение «не 200, а 250 г»."))
    return "\n".join(lines)


def standard_piece_note(count: float, std) -> str:
    """Line under a food entry counted in pieces with a standard weight (app/portions.py)."""
    from app.portions import SIZE_LABEL
    size = tr(SIZE_LABEL[std.size]) + (tr(" — размер не указан") if std.size_assumed else "")
    return (tr("\n≈ {x} шт × {x2} г: стандартный вес, {size}. Точный вес — ответь на это сообщение, например «150 г».", x=num(count), x2=num(std.grams, 0), size=size))


HELP = (
    "Пиши как обычно, говори голосом или присылай фото:\n"
    "• голосом сразу списком: «курица 500 грамм, сметана 15% 100 грамм» → «✏️ Изменить» любую позицию\n"
    "• «съел банан 130 г», «2 крупных яйца», фото продукта на весах, фото этикетки\n"
    "• «начинаю готовить пасту» → ингредиенты → «готово, итоговый вес 1450»\n"
    "• пока другой готовит, на твой продукт бот спросит: в его блюдо или в твой дневник\n"
    "• «2 яйца по 67 г» — вес штуки; «2 крупных яйца» — стандартный вес (≈)\n"
    "• «съел 350 г пасты» — порция приготовленного блюда\n"
    "• исправления: ответь на сообщение бота «не 150, а 180» или «это была индейка»\n"
    "• /dishes — состав блюд, изменить вес или название, убрать ингредиент, удалить блюдо, «🔁 Приготовить снова» с тем же составом\n"
    "Команды: /today /week /day 2026-11-27 /dishes /products /goals 2000 130 70 220 /daystart 5"
)
