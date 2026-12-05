"""Spec-derived tests for app/nutrition.py (docs/PROJECT.md §7).

Written from the specification and the public interface only, without reading
the implementation. Each test cites the spec rule it checks.
"""

from __future__ import annotations

import dataclasses
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.nutrition import (
    ZERO,
    InvalidAmount,
    NeedsDensity,
    NeedsPieceWeight,
    NutritionError,
    Nutrients,
    amount_in_basis,
    atwater_kcal,
    average_of_days,
    dish_per100,
    for_amount,
    grams_of,
    kcal_from_kj,
    label_to_per100,
    local_date,
    net_weight,
    normalize_unit,
    parse_scale,
    raw_weight,
    remaining_to_goal,
    remaining_weight,
    sum_nutrients,
    validate_per100,
)

RIGA = ZoneInfo("Europe/Riga")


def assert_n(actual: Nutrients, kcal: float, protein: float, fat: float, carbs: float, rel: float = 1e-9) -> None:
    assert actual.kcal == pytest.approx(kcal, rel=rel, abs=1e-9)
    assert actual.protein == pytest.approx(protein, rel=rel, abs=1e-9)
    assert actual.fat == pytest.approx(fat, rel=rel, abs=1e-9)
    assert actual.carbs == pytest.approx(carbs, rel=rel, abs=1e-9)


# --------------------------------------------------------------------------- #
# Nutrients value object + exceptions
# --------------------------------------------------------------------------- #


class TestNutrientsType:
    def test_zero_is_default(self):
        assert ZERO == Nutrients()
        assert_n(ZERO, 0, 0, 0, 0)

    def test_add(self):
        s = Nutrients(100, 10, 5, 20) + Nutrients(50, 1, 2, 3)
        assert_n(s, 150, 11, 7, 23)

    def test_scale(self):
        assert_n(Nutrients(200, 10, 8, 30).scale(1.5), 300, 15, 12, 45)

    def test_scale_negative(self):
        assert_n(Nutrients(200, 10, 8, 30).scale(-0.1), -20, -1, -0.8, -3)

    def test_frozen(self):
        n = Nutrients(1, 2, 3, 4)
        with pytest.raises(dataclasses.FrozenInstanceError):
            n.kcal = 5  # type: ignore[misc]

    def test_exception_hierarchy(self):
        assert issubclass(NutritionError, ValueError)
        for exc in (NeedsDensity, NeedsPieceWeight, InvalidAmount):
            assert issubclass(exc, NutritionError)


# --------------------------------------------------------------------------- #
# §7.1 Label -> per 100
# --------------------------------------------------------------------------- #


class TestLabel:
    @pytest.mark.parametrize("basis", ["100g", "100ml"])
    def test_per_100_basis_as_is(self, basis):
        values = Nutrients(250, 8, 12.5, 27)
        assert_n(label_to_per100(values, basis), 250, 8, 12.5, 27)

    def test_per_100_basis_ignores_serving_size(self):
        values = Nutrients(250, 8, 12.5, 27)
        assert_n(label_to_per100(values, "100g", serving_size=30), 250, 8, 12.5, 27)

    def test_serving_granola_bar(self):
        # "per bar 30 g: 120 kcal, P 3, F 4.5, C 18" -> per 100 g = ×100/30
        per100 = label_to_per100(Nutrients(120, 3, 4.5, 18), "serving", serving_size=30)
        assert_n(per100, 400, 10, 15, 60)

    def test_serving_drink_250ml(self):
        per100 = label_to_per100(Nutrients(105, 0, 0, 26.5), "serving", serving_size=250)
        assert_n(per100, 42, 0, 0, 10.6)

    @pytest.mark.parametrize("size", [None, 0, 0.0, -30])
    def test_serving_requires_positive_size(self, size):
        with pytest.raises(InvalidAmount):
            label_to_per100(Nutrients(120, 3, 4.5, 18), "serving", serving_size=size)

    def test_kj_to_kcal(self):
        assert kcal_from_kj(4184) == pytest.approx(1000)
        assert kcal_from_kj(0) == 0
        assert kcal_from_kj(1550) == pytest.approx(1550 / 4.184)  # ≈ 370.46

    def test_kj_only_label_per_serving(self):
        # Latvian label lists only energy in kJ per 40 g serving: 680 kJ.
        kcal = kcal_from_kj(680)
        per100 = label_to_per100(Nutrients(kcal, 4, 6, 20), "serving", serving_size=40)
        assert per100.kcal == pytest.approx(680 / 4.184 * 100 / 40)  # ≈ 406.3
        assert_n(per100, 680 / 4.184 * 2.5, 10, 15, 50)


# --------------------------------------------------------------------------- #
# §7.2 Units, amount -> nutrients
# --------------------------------------------------------------------------- #


class TestNormalizeUnit:
    @pytest.mark.parametrize(
        "amount, unit, expected",
        [
            (130, "g", (130, "g")),
            (130, "gr", (130, "g")),
            (130, "гр", (130, "g")),
            (130, "г", (130, "g")),
            (1.25, "kg", (1250, "g")),
            (1.25, "кг", (1250, "g")),
            (250, "ml", (250, "ml")),
            (250, "мл", (250, "ml")),
            (0.5, "l", (500, "ml")),
            (0.5, "л", (500, "ml")),
            (2, "pcs", (2, "pcs")),
            (2, "шт", (2, "pcs")),
        ],
    )
    def test_known_units(self, amount, unit, expected):
        value, norm = normalize_unit(amount, unit)
        assert norm == expected[1]
        assert value == pytest.approx(expected[0])

    @pytest.mark.parametrize("unit", ["KG", "Kg", "G", "ML", "L", "КГ", "Г", "ШТ", "PCS"])
    def test_case_insensitive(self, unit):
        normalize_unit(1, unit)  # must not raise

    def test_case_insensitive_values(self):
        assert normalize_unit(1.5, "KG") == (pytest.approx(1500), "g")
        assert normalize_unit(2, "Л") == (pytest.approx(2000), "ml")

    @pytest.mark.parametrize("unit", ["lb", "oz", "cup", "", "spoon"])
    def test_unknown_unit(self, unit):
        with pytest.raises(InvalidAmount):
            normalize_unit(100, unit)

    @pytest.mark.parametrize("amount", [0, 0.0, -1, -0.001])
    def test_non_positive_amount(self, amount):
        with pytest.raises(InvalidAmount):
            normalize_unit(amount, "g")


class TestAmountInBasis:
    def test_same_unit_grams(self):
        value, approx_ = amount_in_basis(200, "g", "g")
        assert value == pytest.approx(200)
        assert approx_ is False

    def test_kg_to_g(self):
        value, approx_ = amount_in_basis(1.2, "kg", "g")
        assert value == pytest.approx(1200)
        assert approx_ is False

    def test_l_to_ml(self):
        value, approx_ = amount_in_basis(0.5, "l", "ml")
        assert value == pytest.approx(500)
        assert approx_ is False

    def test_ml_to_g_multiplies_by_density(self):
        # cream 200 ml, density 1.01 g/ml, product stored per 100 g
        value, approx_ = amount_in_basis(200, "ml", "g", density_g_per_ml=1.01)
        assert value == pytest.approx(202)
        assert approx_ is False

    def test_g_to_ml_divides_by_density(self):
        # oil 92 g weighed, product stored per 100 ml, density 0.92
        value, approx_ = amount_in_basis(92, "g", "ml", density_g_per_ml=0.92)
        assert value == pytest.approx(100)
        assert approx_ is False

    def test_kg_to_ml_via_density(self):
        value, _ = amount_in_basis(1.03, "kg", "ml", density_g_per_ml=1.03)
        assert value == pytest.approx(1000)

    def test_ml_to_g_without_density_never_assumes_1(self):
        with pytest.raises(NeedsDensity):
            amount_in_basis(200, "ml", "g")

    def test_g_to_ml_without_density(self):
        with pytest.raises(NeedsDensity):
            amount_in_basis(200, "g", "ml", density_g_per_ml=None)

    def test_density_irrelevant_for_same_basis(self):
        value, _ = amount_in_basis(250, "ml", "ml", density_g_per_ml=1.03)
        assert value == pytest.approx(250)

    def test_pieces_use_piece_weight_and_are_approximate(self):
        # 2 eggs, 55 g each
        value, approx_ = amount_in_basis(2, "pcs", "g", piece_weight_g=55)
        assert value == pytest.approx(110)
        assert approx_ is True

    def test_pieces_russian_unit(self):
        value, approx_ = amount_in_basis(3, "шт", "g", piece_weight_g=120)
        assert value == pytest.approx(360)
        assert approx_ is True

    def test_pieces_without_piece_weight(self):
        with pytest.raises(NeedsPieceWeight):
            amount_in_basis(2, "pcs", "g")

    def test_pieces_into_ml_basis_needs_density(self):
        # piece weight is in grams; ml basis requires density on top
        value, approx_ = amount_in_basis(2, "pcs", "ml", density_g_per_ml=1.2, piece_weight_g=60)
        assert value == pytest.approx(100)
        assert approx_ is True
        with pytest.raises(NeedsDensity):
            amount_in_basis(2, "pcs", "ml", piece_weight_g=60)

    def test_unknown_unit_rejected(self):
        with pytest.raises(InvalidAmount):
            amount_in_basis(1, "lb", "g")

    def test_non_positive_amount_rejected(self):
        with pytest.raises(InvalidAmount):
            amount_in_basis(0, "g", "g")


class TestGramsOf:
    def test_grams(self):
        assert grams_of(200, "g") == pytest.approx(200)

    def test_kg(self):
        assert grams_of(1.2, "кг") == pytest.approx(1200)

    def test_ml_with_density(self):
        assert grams_of(200, "ml", density_g_per_ml=1.01) == pytest.approx(202)

    def test_litres_with_density(self):
        assert grams_of(0.5, "l", density_g_per_ml=0.92) == pytest.approx(460)

    def test_ml_without_density_is_unknown(self):
        assert grams_of(200, "ml") is None

    def test_pieces(self):
        assert grams_of(2, "pcs", piece_weight_g=55) == pytest.approx(110)

    def test_pieces_without_weight_is_unknown(self):
        assert grams_of(2, "pcs") is None


class TestNetWeight:
    def test_tare_from_spec(self):
        # "итог 1850, кастрюля 600" -> 1250 г
        assert net_weight(1850, 600) == pytest.approx(1250)

    def test_no_tare(self):
        assert net_weight(1250, None) == pytest.approx(1250)

    @pytest.mark.parametrize("gross, tare", [(600, 600), (500, 600), (0, None), (-5, None)])
    def test_non_positive_net(self, gross, tare):
        with pytest.raises(InvalidAmount):
            net_weight(gross, tare)


class TestForAmount:
    BANANA = Nutrients(89, 1.09, 0.33, 22.84)

    def test_banana_130g(self):
        assert_n(for_amount(self.BANANA, 130), 115.7, 1.417, 0.429, 29.692)

    def test_100_is_identity(self):
        assert_n(for_amount(self.BANANA, 100), 89, 1.09, 0.33, 22.84)

    def test_zero_amount(self):
        assert_n(for_amount(self.BANANA, 0), 0, 0, 0, 0)

    def test_negative_amount_is_loss(self):
        oil = Nutrients(884, 0, 100, 0)
        assert_n(for_amount(oil, -5), -44.2, 0, -5, 0)


# --------------------------------------------------------------------------- #
# §7.3 Dish — realistic pasta scenario
# --------------------------------------------------------------------------- #

CHICKEN = Nutrients(120, 22.5, 2.6, 0)  # per 100 g raw
PASTA = Nutrients(350, 12, 1.5, 71)  # per 100 g dry
CREAM = Nutrients(200, 2.5, 20, 3.5)  # per 100 g, density 1.01
OIL = Nutrients(884, 0, 100, 0)  # per 100 g
CREAM_DENSITY = 1.01


def _pasta_rows():
    """Return (nutrients, grams) for each ingredient as the cooking service would."""
    rows = []
    for per100, amount, unit, density in [
        (CHICKEN, 500, "g", None),
        (PASTA, 300, "g", None),
        (CREAM, 200, "ml", CREAM_DENSITY),
        (OIL, 15, "g", None),
    ]:
        in_basis, approx_ = amount_in_basis(amount, unit, "g", density_g_per_ml=density)
        assert approx_ is False
        rows.append((for_amount(per100, in_basis), grams_of(amount, unit, density_g_per_ml=density)))
    return rows


# Hand-computed expectations
PASTA_TOTAL = (2186.6, 153.55, 72.9, 220.07)  # 600+1050+404+132.6 etc.
PASTA_RAW = 1017.0  # 500 + 300 + 202 + 15


class TestDish:
    def test_totals_and_raw_weight(self):
        rows = _pasta_rows()
        totals = sum_nutrients(n for n, _ in rows)
        assert_n(totals, *PASTA_TOTAL)
        assert raw_weight(g for _, g in rows) == pytest.approx(PASTA_RAW)

    def test_measured_final_weight_per100_and_portion(self):
        totals = sum_nutrients(n for n, _ in _pasta_rows())
        per100 = dish_per100(totals, 1450)
        k, p, f, c = PASTA_TOTAL
        assert_n(per100, k / 14.5, p / 14.5, f / 14.5, c / 14.5)
        assert per100.kcal == pytest.approx(150.8, abs=0.01)

        portion = for_amount(per100, 350)
        assert_n(portion, k * 350 / 1450, p * 350 / 1450, f * 350 / 1450, c * 350 / 1450)
        assert portion.kcal == pytest.approx(527.8, abs=0.05)

    def test_whole_dish_portion_equals_totals(self):
        totals = sum_nutrients(n for n, _ in _pasta_rows())
        assert_n(for_amount(dish_per100(totals, 1450), 1450), *PASTA_TOTAL)

    def test_estimated_final_weight_is_raw_weight(self):
        rows = _pasta_rows()
        totals = sum_nutrients(n for n, _ in rows)
        estimated = raw_weight(g for _, g in rows)
        per100 = dish_per100(totals, estimated)
        k, p, f, c = PASTA_TOTAL
        assert_n(per100, k / 10.17, p / 10.17, f / 10.17, c / 10.17)

    def test_loss_row_reduces_totals_and_raw_weight(self):
        rows = _pasta_rows()
        # 5 g of oil left in the pan -> negative amount row
        rows.append((for_amount(OIL, -5), -5.0))
        totals = sum_nutrients(n for n, _ in rows)
        k, p, f, c = PASTA_TOTAL
        assert_n(totals, k - 44.2, p, f - 5, c)
        assert raw_weight(g for _, g in rows) == pytest.approx(PASTA_RAW - 5)

    def test_raw_weight_unknown_if_any_ingredient_unknown(self):
        assert raw_weight([500, 300, None, 15]) is None

    def test_sum_nutrients_empty_is_zero(self):
        assert_n(sum_nutrients([]), 0, 0, 0, 0)

    def test_sum_nutrients_accepts_generator(self):
        assert_n(sum_nutrients(Nutrients(1, 1, 1, 1) for _ in range(3)), 3, 3, 3, 3)

    @pytest.mark.parametrize("final", [0, 0.0, -100])
    def test_final_weight_must_be_positive(self, final):
        with pytest.raises(InvalidAmount):
            dish_per100(Nutrients(1000, 50, 30, 100), final)

    def test_final_weight_with_tare(self):
        totals = sum_nutrients(n for n, _ in _pasta_rows())
        per100 = dish_per100(totals, net_weight(2050, 600))
        assert per100.kcal == pytest.approx(PASTA_TOTAL[0] / 14.5)


class TestRemaining:
    def test_after_two_portions(self):
        assert remaining_weight(1450, [350, 400]) == pytest.approx(700)

    def test_no_portions(self):
        assert remaining_weight(1450, []) == pytest.approx(1450)

    def test_accepts_generator(self):
        assert remaining_weight(1000, (x for x in [100, 200])) == pytest.approx(700)

    def test_may_be_negative(self):
        # portions heavier than the dish -> negative (warning is a UI concern)
        assert remaining_weight(500, [300, 250]) == pytest.approx(-50)


# --------------------------------------------------------------------------- #
# §7.5 validate_per100
# --------------------------------------------------------------------------- #


class TestAtwater:
    def test_formula(self):
        assert atwater_kcal(Nutrients(0, 10, 10, 10)) == pytest.approx(40 + 90 + 40)

    def test_ignores_label_kcal(self):
        assert atwater_kcal(Nutrients(9999, 1, 0, 0)) == pytest.approx(4)


class TestValidatePer100:
    @pytest.mark.parametrize(
        "n",
        [
            Nutrients(89, 1.09, 0.33, 22.84),  # banana
            Nutrients(884, 0, 100, 0),  # oil: atwater 900, diff 16 <= 176.8
            Nutrients(717, 0.85, 81.1, 0.06),  # butter
            Nutrients(0, 0, 0, 0),  # water
            Nutrients(0, 0, 0, 3),  # diet soda-ish: diff 12 <= 15
            Nutrients(120, 22.5, 2.6, 0),  # chicken
        ],
    )
    def test_clean_products(self, n):
        v = validate_per100(n)
        assert v.ok
        assert v.errors == []
        assert v.warnings == []

    @pytest.mark.parametrize(
        "n",
        [
            Nutrients(-1, 0, 0, 0),
            Nutrients(100, -0.1, 0, 25),
            Nutrients(100, 0, -0.1, 25),
            Nutrients(100, 0, 0, -0.1),
        ],
    )
    def test_negative_is_error(self, n):
        v = validate_per100(n)
        assert not v.ok
        assert v.errors

    @pytest.mark.parametrize(
        "n",
        [
            Nutrients(404, 101, 0, 0),
            Nutrients(909, 0, 101, 0),
            Nutrients(404, 0, 0, 101),
        ],
    )
    def test_macro_over_100_is_error(self, n):
        assert not validate_per100(n).ok

    def test_macro_exactly_100_is_allowed(self):
        assert validate_per100(Nutrients(900, 0, 100, 0)).ok
        assert validate_per100(Nutrients(400, 0, 0, 100)).ok

    def test_macro_sum_over_105_is_error(self):
        # 40 + 30 + 36 = 106
        v = validate_per100(Nutrients(574, 40, 30, 36))
        assert not v.ok

    def test_macro_sum_exactly_105_is_allowed(self):
        # 40 + 30 + 35 = 105; atwater 570
        v = validate_per100(Nutrients(570, 40, 30, 35))
        assert v.ok

    def test_kcal_over_950_is_error(self):
        assert not validate_per100(Nutrients(951, 0, 100, 0)).ok

    def test_kcal_exactly_950_is_not_error(self):
        v = validate_per100(Nutrients(950, 0, 100, 0))
        assert v.ok  # diff 50 <= 190, so also no warning
        assert v.warnings == []

    def test_sugar_free_gum_polyols_warning_only(self):
        # polyols listed as carbs: atwater 4*95 = 380 vs label 200 -> diff 180 > 40
        v = validate_per100(Nutrients(200, 0, 0, 95))
        assert v.ok
        assert v.errors == []
        assert v.warnings

    def test_high_fiber_bread_warning_only(self):
        # label 220 kcal; atwater 4*9 + 4*48 + 9*3 = 255 -> diff 35 <= 44 -> clean
        assert validate_per100(Nutrients(220, 9, 3, 48)).warnings == []
        # label 180 kcal; diff 75 > 36 -> warning
        v = validate_per100(Nutrients(180, 9, 3, 48))
        assert v.ok
        assert v.warnings

    def test_alcohol_warning_only(self):
        # 40% vodka: 231 kcal, no macros -> diff 231 > 46.2
        v = validate_per100(Nutrients(231, 0, 0, 0))
        assert v.ok
        assert v.warnings

    def test_warning_threshold_is_20_percent_strict(self):
        # kcal 100, atwater 120 -> diff 20 == max(20, 15) -> not a warning
        assert validate_per100(Nutrients(100, 0, 0, 30)).warnings == []
        # kcal 100, atwater 124 -> diff 24 > 20 -> warning
        assert validate_per100(Nutrients(100, 0, 0, 31)).warnings

    def test_warning_threshold_floor_15_kcal(self):
        # kcal 50: 20% = 10, so floor 15 applies
        assert validate_per100(Nutrients(50, 0, 0, 16.25)).warnings == []  # diff 15
        assert validate_per100(Nutrients(50, 0, 0, 16.5)).warnings  # diff 16

    def test_warning_threshold_low_kcal(self):
        # kcal 10, carbs 7 -> atwater 28, diff 18 > 15 -> warning
        assert validate_per100(Nutrients(10, 0, 0, 7)).warnings

    def test_label_kcal_too_high_vs_macros_warns(self):
        # direction of difference must not matter (absolute value)
        assert validate_per100(Nutrients(300, 0, 0, 30)).warnings  # atwater 120

    def test_errors_and_warnings_are_lists_of_str(self):
        v = validate_per100(Nutrients(-1, 0, 0, 95))
        assert isinstance(v.errors, list) and all(isinstance(e, str) for e in v.errors)
        assert isinstance(v.warnings, list) and all(isinstance(w, str) for w in v.warnings)


# --------------------------------------------------------------------------- #
# §7.7 Scale readings
# --------------------------------------------------------------------------- #


class TestParseScale:
    @pytest.mark.parametrize(
        "raw, value, unit",
        [
            ("1,250 kg", 1250, "g"),
            ("1.250 kg", 1250, "g"),
            ("0.350kg", 350, "g"),
            ("350 g", 350, "g"),
            ("350g", 350, "g"),
            ("350г", 350, "g"),
            ("350 гр", 350, "g"),
            ("1,25 кг", 1250, "g"),
            ("12,5 g", 12.5, "g"),
            ("250 ml", 250, "ml"),
            ("250мл", 250, "ml"),
            ("0,5 л", 500, "ml"),
            ("1.5 l", 1500, "ml"),
            ("  350 g  ", 350, "g"),
        ],
    )
    def test_valid(self, raw, value, unit):
        result = parse_scale(raw)
        assert result is not None, raw
        v, u = result
        assert u == unit
        assert v == pytest.approx(value)

    @pytest.mark.parametrize(
        "raw",
        [
            None,
            "",
            "   ",
            "1.250",  # no unit -> user text/question decides
            "350",
            "-12 g",
            "0 g",
            "0,000 kg",
            "12 lb",
            "1.2 lb",
            "5 oz",
            "lb",
            "abc",
            "g",
        ],
    )
    def test_rejected(self, raw):
        assert parse_scale(raw) is None


# --------------------------------------------------------------------------- #
# §7.6 Day boundary and stats
# --------------------------------------------------------------------------- #


def riga(*args) -> datetime:
    return datetime(*args, tzinfo=RIGA)


class TestLocalDate:
    def test_spec_example_0130_belongs_to_previous_day(self):
        # "Еда в 01:30 при границе 05:00 относится к предыдущим суткам."
        assert local_date(riga(2026, 11, 28, 1, 30), 5) == date(2026, 11, 27)

    def test_boundary_inclusive_at_start_hour(self):
        assert local_date(riga(2026, 11, 28, 5, 0), 5) == date(2026, 11, 28)
        assert local_date(riga(2026, 11, 28, 4, 59), 5) == date(2026, 11, 27)

    def test_second_user_boundary_2(self):
        assert local_date(riga(2026, 11, 28, 1, 30), 2) == date(2026, 11, 27)
        assert local_date(riga(2026, 11, 28, 2, 30), 2) == date(2026, 11, 28)

    def test_day_start_zero_is_calendar_date(self):
        assert local_date(riga(2026, 11, 28, 0, 5), 0) == date(2026, 11, 28)
        assert local_date(riga(2026, 11, 27, 23, 55), 0) == date(2026, 11, 27)

    def test_utc_input_is_converted_to_riga_winter(self):
        # 23:30 UTC = 01:30 EET (UTC+2) next day
        moment = datetime(2026, 11, 27, 23, 30, tzinfo=timezone.utc)
        assert local_date(moment, 5) == date(2026, 11, 27)
        assert local_date(moment, 0) == date(2026, 11, 28)

    def test_utc_input_is_converted_to_riga_summer(self):
        # 01:30 UTC = 04:30 EEST (UTC+3)
        moment = datetime(2026, 7, 15, 1, 30, tzinfo=timezone.utc)
        assert local_date(moment, 5) == date(2026, 7, 14)
        assert local_date(moment, 2) == date(2026, 7, 15)

    def test_other_offset_input(self):
        # 10:00 in UTC+9 = 01:00 UTC = 03:00 EET
        moment = datetime(2026, 11, 28, 10, 0, tzinfo=timezone(timedelta(hours=9)))
        assert local_date(moment, 5) == date(2026, 11, 27)
        assert local_date(moment, 2) == date(2026, 11, 28)

    def test_dst_spring_forward_day(self):
        # 2026-03-29: Riga jumps 03:00 EET -> 04:00 EEST at 01:00 UTC
        before = datetime(2026, 3, 29, 0, 30, tzinfo=timezone.utc)  # 02:30 EET
        after = datetime(2026, 3, 29, 1, 30, tzinfo=timezone.utc)  # 04:30 EEST
        late = datetime(2026, 3, 29, 2, 30, tzinfo=timezone.utc)  # 05:30 EEST
        assert local_date(before, 5) == date(2026, 3, 28)
        assert local_date(after, 5) == date(2026, 3, 28)
        assert local_date(late, 5) == date(2026, 3, 29)
        assert local_date(before, 2) == date(2026, 3, 29)

    def test_dst_fall_back_day(self):
        # 2026-10-25: Riga 04:00 EEST -> 03:00 EET at 01:00 UTC
        t1 = datetime(2026, 10, 25, 0, 30, tzinfo=timezone.utc)  # 03:30 EEST
        t2 = datetime(2026, 10, 25, 1, 30, tzinfo=timezone.utc)  # 03:30 EET
        t3 = datetime(2026, 10, 25, 3, 0, tzinfo=timezone.utc)  # 05:00 EET
        assert local_date(t1, 5) == date(2026, 10, 24)
        assert local_date(t2, 5) == date(2026, 10, 24)
        assert local_date(t3, 5) == date(2026, 10, 25)

    def test_explicit_tz_argument(self):
        moment = datetime(2026, 11, 28, 3, 0, tzinfo=timezone.utc)
        assert local_date(moment, 5, tz="UTC") == date(2026, 11, 27)
        assert local_date(moment, 2, tz="UTC") == date(2026, 11, 28)

    def test_naive_datetime_rejected(self):
        with pytest.raises(ValueError):
            local_date(datetime(2026, 11, 28, 1, 30), 5)


class TestGoalsAndAverages:
    def test_remaining_to_goal(self):
        assert remaining_to_goal(2000, 1240) == pytest.approx(760)

    def test_remaining_can_be_negative(self):
        assert remaining_to_goal(2000, 2300) == pytest.approx(-300)

    def test_no_goal(self):
        assert remaining_to_goal(None, 1240) is None

    def test_average_empty(self):
        assert average_of_days({}) is None

    def test_average_over_days_with_entries(self):
        days = {
            date(2026, 11, 21): Nutrients(1800, 100, 60, 200),
            date(2026, 11, 23): Nutrients(2200, 140, 80, 240),
            date(2026, 11, 24): Nutrients(2000, 120, 70, 220),
        }
        # mean over 3 recorded days, not over 7
        assert_n(average_of_days(days), 2000, 120, 70, 220)

    def test_average_single_day(self):
        assert_n(average_of_days({date(2026, 11, 27): Nutrients(1500, 90, 50, 160)}), 1500, 90, 50, 160)
