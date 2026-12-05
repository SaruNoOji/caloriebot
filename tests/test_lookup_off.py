import httpx
import pytest
import respx

from app.lookup.off import fetch_by_barcode
from app.lookup.types import ExternalLookupError

BARCODE = "5000112637922"
URL = f"https://world.openfoodfacts.org/api/v2/product/{BARCODE}.json"
UA = "CalorieBot-test/0.1"


def product(nutriments=None, **fields):
    base = {
        "product_name": "Coca Cola",
        "brands": "Coca-Cola",
        "quantity": "330 g",
        "nutriments": {
            "energy-kcal_100g": 42.1,
            "proteins_100g": 0,
            "fat_100g": 0,
            "carbohydrates_100g": 10.6,
        }
        if nutriments is None
        else nutriments,
    }
    base.update(fields)
    return {"code": BARCODE, "status": 1, "product": base}


async def fetch():
    async with httpx.AsyncClient() as client:
        return await fetch_by_barcode(client, BARCODE, UA)


@respx.mock
async def test_found_product():
    route = respx.get(URL).mock(return_value=httpx.Response(200, json=product()))
    food = await fetch()
    assert food is not None
    assert food.name == "Coca Cola"
    assert food.brand == "Coca-Cola"
    assert food.basis == "g"
    assert food.per100.kcal == pytest.approx(42.1)
    assert food.per100.carbs == pytest.approx(10.6)
    assert (food.source, food.source_ref, food.barcode) == ("off", BARCODE, BARCODE)
    assert food.warnings == ()
    request = route.calls.last.request
    assert request.headers["User-Agent"] == UA
    assert "nutriments" in request.url.params["fields"]


@respx.mock
async def test_name_fallback_to_localized():
    respx.get(URL).mock(
        return_value=httpx.Response(
            200, json=product(product_name="", product_name_lv="Piens", product_name_ru="Молоко")
        )
    )
    food = await fetch()
    assert food.name == "Piens"


@respx.mock
async def test_not_found_status_0():
    respx.get(URL).mock(
        return_value=httpx.Response(200, json={"code": BARCODE, "status": 0, "status_verbose": "product not found"})
    )
    assert await fetch() is None


@respx.mock
async def test_http_404_is_not_found():
    respx.get(URL).mock(return_value=httpx.Response(404, json={"status": 0}))
    assert await fetch() is None


@respx.mock
async def test_missing_nutrient_returns_none():
    nutr = {"energy-kcal_100g": 42.1, "proteins_100g": 0, "carbohydrates_100g": 10.6}  # no fat
    respx.get(URL).mock(return_value=httpx.Response(200, json=product(nutriments=nutr)))
    assert await fetch() is None


@respx.mock
async def test_kj_fallback():
    nutr = {"energy-kj_100g": 418.4, "proteins_100g": 5, "fat_100g": 2, "carbohydrates_100g": 10}
    respx.get(URL).mock(return_value=httpx.Response(200, json=product(nutriments=nutr)))
    food = await fetch()
    assert food.per100.kcal == pytest.approx(100.0)


@respx.mock
async def test_energy_100g_is_kj():
    nutr = {"energy_100g": "836.8", "proteins_100g": 5, "fat_100g": 2, "carbohydrates_100g": 35}
    respx.get(URL).mock(return_value=httpx.Response(200, json=product(nutriments=nutr)))
    food = await fetch()
    assert food.per100.kcal == pytest.approx(200.0)


@pytest.mark.parametrize("quantity", ["1 l", "500 ml", "33cl", "1,5 L", "6 x 330 ml"])
@respx.mock
async def test_ml_basis(quantity):
    respx.get(URL).mock(return_value=httpx.Response(200, json=product(quantity=quantity)))
    assert (await fetch()).basis == "ml"


@pytest.mark.parametrize("quantity", ["500 g", "1 kg", "1 lb", "", None])
@respx.mock
async def test_g_basis(quantity):
    respx.get(URL).mock(return_value=httpx.Response(200, json=product(quantity=quantity)))
    assert (await fetch()).basis == "g"


@respx.mock
async def test_validation_error_returns_none():
    nutr = {"energy-kcal_100g": 500, "proteins_100g": 60, "fat_100g": 30, "carbohydrates_100g": 40}
    respx.get(URL).mock(return_value=httpx.Response(200, json=product(nutriments=nutr)))
    assert await fetch() is None


@respx.mock
async def test_validation_warning_kept():
    nutr = {"energy-kcal_100g": 300, "proteins_100g": 1, "fat_100g": 1, "carbohydrates_100g": 10}
    respx.get(URL).mock(return_value=httpx.Response(200, json=product(nutriments=nutr)))
    food = await fetch()
    assert food is not None
    assert food.warnings == ("kcal does not match 4/4/9 estimate",)


@pytest.mark.parametrize("barcode", ["1234567", "123456789012345", "12345abc", "", "../../x"])
@respx.mock(assert_all_called=False)
async def test_invalid_barcode_makes_no_request(barcode):
    route = respx.get(url__startswith="https://world.openfoodfacts.org/")
    async with httpx.AsyncClient() as client:
        assert await fetch_by_barcode(client, barcode, UA) is None
    assert not route.called


@pytest.mark.parametrize("status", [500, 502, 503, 429])
@respx.mock
async def test_server_errors_raise(status):
    respx.get(URL).mock(return_value=httpx.Response(status))
    with pytest.raises(ExternalLookupError):
        await fetch()


@respx.mock
async def test_timeout_raises():
    respx.get(URL).mock(side_effect=httpx.ReadTimeout("timed out"))
    with pytest.raises(ExternalLookupError):
        await fetch()
