import httpx
import pytest
import respx

from app.lookup.types import ExternalLookupError
from app.lookup.usda import UsdaCandidate, search, to_external
from app.nutrition import Nutrients

URL = "https://api.nal.usda.gov/fdc/v1/foods/search"
KEY = "SECRET-KEY-123"


def nutrient(number, value, unit="G", name="x"):
    return {"nutrientNumber": number, "nutrientName": name, "unitName": unit, "value": value}


def food(fdc_id, description, nutrients, data_type="SR Legacy"):
    return {"fdcId": fdc_id, "description": description, "dataType": data_type, "foodNutrients": nutrients}


MACROS = [nutrient("203", 1.09), nutrient("204", 0.33), nutrient("205", 22.8)]


async def run(foods=None, response=None):
    respx.get(URL).mock(return_value=response or httpx.Response(200, json={"totalHits": len(foods), "foods": foods}))
    async with httpx.AsyncClient() as client:
        return await search(client, "banana raw", KEY)


@respx.mock
async def test_energy_208_preferred_and_request_params():
    foods = [food(173944, "Bananas, raw", [
        nutrient("268", 371, "kJ"),
        *MACROS,
        nutrient("958", 95.0, "KCAL"),
        nutrient("208", 89.0, "KCAL"),
    ])]
    result = await run(foods)
    assert result == [UsdaCandidate(173944, "Bananas, raw", "SR Legacy", result[0].per100)]
    assert result[0].per100.kcal == 89.0
    assert result[0].per100.protein == pytest.approx(1.09)
    params = respx.calls.last.request.url.params
    assert params["dataType"] == "Foundation,SR Legacy"
    assert params["pageSize"] == "8"
    assert params["query"] == "banana raw"


@respx.mock
async def test_energy_958_then_957_then_kj():
    foods = [
        food(1, "Atwater specific", [*MACROS, nutrient("957", 90.0, "KCAL"), nutrient("958", 93.0, "KCAL")], "Foundation"),
        food(2, "Atwater general", [*MACROS, nutrient("957", 90.0, "KCAL")], "Foundation"),
        food(3, "kJ only", [*MACROS, nutrient("268", 418.4, "kJ")]),
    ]
    result = await run(foods)
    assert [c.per100.kcal for c in result] == [93.0, 90.0, pytest.approx(100.0)]
    assert result[0].data_type == "Foundation"


@respx.mock
async def test_208_in_kj_unit_is_not_kcal():
    foods = [food(1, "odd", [*MACROS, nutrient("208", 371, "kJ")])]
    assert await run(foods) == []


@respx.mock
async def test_skips_incomplete_and_invalid_candidates():
    foods = [
        food(1, "no energy", MACROS),
        food(2, "no fat", [nutrient("203", 1), nutrient("205", 20), nutrient("208", 89, "KCAL")]),
        food(3, "null value", [nutrient("203", None), nutrient("204", 0.3), nutrient("205", 20), nutrient("208", 89, "KCAL")]),
        food(4, "invalid", [nutrient("203", 80), nutrient("204", 30), nutrient("205", 10), nutrient("208", 600, "KCAL")]),
        food(5, "ok", [*MACROS, nutrient("208", 89.0, "KCAL")]),
    ]
    result = await run(foods)
    assert [c.fdc_id for c in result] == [5]


@respx.mock
async def test_no_foods_is_empty_list():
    assert await run([]) == []


def test_to_external():
    c = UsdaCandidate(173944, "Bananas, raw", "SR Legacy", Nutrients(89, 1.09, 0.33, 22.8))
    ext = to_external(c)
    assert (ext.name, ext.brand, ext.basis, ext.source, ext.source_ref, ext.barcode) == (
        "Bananas, raw", None, "g", "usda", "173944", None,
    )
    assert ext.per100 == c.per100
    assert ext.warnings == ()


@pytest.mark.parametrize("status", [403, 429, 500, 503])
@respx.mock
async def test_http_errors_raise_without_key(status):
    with pytest.raises(ExternalLookupError) as exc_info:
        await run(response=httpx.Response(status, text=f"error for api_key={KEY}"))
    assert KEY not in str(exc_info.value)
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__context__ is None


@respx.mock
async def test_timeout_raises_without_key():
    respx.get(URL).mock(side_effect=httpx.ReadTimeout(f"timeout on {URL}?api_key={KEY}"))
    async with httpx.AsyncClient() as client:
        with pytest.raises(ExternalLookupError) as exc_info:
            await search(client, "banana", KEY)
    assert KEY not in str(exc_info.value)
    assert KEY not in repr(exc_info.value)
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__suppress_context__  # chained httpx error hidden from tracebacks
