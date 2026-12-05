"""eval/run_eval.py: scoring, budget stop, dry run. HTTP is always mocked with respx."""

import json

import httpx
import pytest
import respx
import yaml
from PIL import Image

from app.ai.schemas import AIResult
from eval.run_eval import close, parse_models, prepare_image, run, score

BASE = "https://ai.test.invalid/v1"
URL = BASE + "/chat/completions"


def ai_result(**item_over) -> dict:
    item = dict(
        name="греческий йогурт", name_en="greek yogurt", brand="Tere", variant=None, state="na",
        quantity=None, unit=None, quantity_source="scale", scale_raw="1,250 kg", tare_g=None,
        barcode="4740125000123",
        label=dict(basis="100g", serving_size=None, serving_unit=None, kcal=250, kj=None,
                   protein=10.1, fat=5.0, carbs=40.0),
        is_cooked_dish=False, is_loss=False,
    )
    item.update(item_over)
    return dict(intent="log_food", items=[item], dish_name=None, final_weight=None, correction=None,
                goals=None, day_start_hour=None, day_offset=0, choice=None, question=None)


def reply(content, tin=3000, tout=500) -> httpx.Response:
    text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}],
                                     "usage": {"prompt_tokens": tin, "completion_tokens": tout}})


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_BASE_URL", BASE)
    monkeypatch.setenv("AI_API_KEY", "test-key")
    photos = tmp_path / "photos"
    photos.mkdir()
    Image.new("RGB", (64, 48), (200, 120, 40)).save(photos / "p.jpg")

    def make(cases: list[dict], *extra: str) -> list[str]:
        cases_file = tmp_path / "cases.yaml"
        cases_file.write_text(yaml.safe_dump(cases, allow_unicode=True), encoding="utf-8")
        return ["--cases", str(cases_file), "--photos", str(photos), "--results-dir", str(tmp_path / "results"),
                "--env-file", str(tmp_path / "missing.env"), *extra]

    return make


GOOD = {"id": "good", "photos": ["p.jpg"], "expect": {
    "intent": "log_food", "name_contains": ["ЙОГУРТ"], "brand_contains": "tere", "scale_g": 1250.8,
    "label": {"basis": "100g", "kcal": 245.5, "protein": 10.0, "fat": 5, "carbs": 40},
    "barcode": "4740125000123"}}
BAD = {"id": "bad", "photos": ["p.jpg"], "text": "съел 150 г", "expect": {
    "intent": "cook_add", "name_contains": ["творог"], "scale_g": 1252, "label": {"kcal": 240}}}
BROKEN = {"id": "broken", "photos": ["p.jpg"], "expect": {"scale_g": 1250}}


@respx.mock
async def test_full_run_scores_and_reports(setup):
    route = respx.post(URL).mock(side_effect=[
        reply(ai_result()), reply(ai_result()), reply("not json"), reply("{}"),
    ])
    out = await run(setup([GOOD, BAD, BROKEN], "--models", "test-model:low", "--max-cost", "5", "--yes"))

    assert route.call_count == 4  # 3 cases + one validation retry for "broken"
    body = json.loads(route.calls[0].request.content)
    assert body["model"] == "test-model" and body["reasoning_effort"] == "low"
    assert body["messages"][1]["content"][-1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert "USER MESSAGE: съел 150 г" in json.dumps(json.loads(route.calls[1].request.content), ensure_ascii=False)

    recs = {r.case_id: r for r in out["records"]}
    assert all(recs["good"].checks.values()) and len(recs["good"].checks) == 6
    assert not any(recs["bad"].checks.values())
    assert recs["broken"].error and recs["broken"].checks == {"scale": False}

    s = out["summary"]["test-model:low"]
    assert s["acc"]["scale"] == (1, 3) and s["acc"]["label"] == (1, 2) and s["acc"]["brand"] == (1, 1)
    assert s["json_fail"] == 1 and s["calls"] == 3
    # 4 calls x (3000 in * 0.10 + 500 out * 0.50) / 1M at default prices
    assert s["cost"] == pytest.approx(4 * (3000 * 0.10 + 500 * 0.50) / 1e6)
    assert not out["stopped"]
    text = out["report"].read_text(encoding="utf-8")
    assert "| broken | ERR |" in text and "scale✓" in text and "1/3 (33%)" in text


@respx.mock
async def test_max_cost_stops_run(setup, capsys):
    # each call costs (300k + 300k tokens) at $1/1M = $0.60
    route = respx.post(URL).mock(return_value=reply(ai_result(), tin=300_000, tout=300_000))
    argv = setup([GOOD, BAD, BROKEN], "--models", "a:low,b:medium", "--max-cost", "1.00",
                 "--price-in", "1", "--price-out", "1", "--yes")
    out = await run(argv)

    assert route.call_count == 2 and len(out["records"]) == 2
    assert [r.spec for r in out["records"]] == ["a:low", "b:medium"]  # same case for both models first
    assert out["stopped"] and out["spent"] == pytest.approx(1.2)
    assert "STOPPED" in capsys.readouterr().out


@respx.mock
async def test_without_yes_no_http_call(setup, capsys, monkeypatch):
    monkeypatch.delenv("AI_API_KEY")  # estimate must work without a key
    route = respx.post(URL).mock(return_value=reply(ai_result()))
    out = await run(setup([GOOD, BAD], "--models", "m1:low,m2", "--max-cost", "1"))

    assert out is None and route.call_count == 0 and not respx.calls
    printed = capsys.readouterr().out
    assert "4 calls" in printed and "--yes" in printed
    # 4 * (3000*0.10 + 1500*0.50)/1M
    assert "$0.0042" in printed


def test_close_tolerance():
    assert close(245.5, 250) and not close(244.9, 250)  # 2% of 250 = 5
    assert close(0.2, 0.0) and not close(0.3, 0.0)  # absolute 0.2 for small values
    assert not close(None, 1)


def test_score_scale_unparseable_is_miss():
    res = AIResult.model_validate(ai_result(scale_raw="1250"))  # no unit -> parse_scale None
    assert score({"scale_g": 1250}, res) == {"scale": False}
    res = AIResult.model_validate(ai_result(scale_raw="1249,2 g"))
    assert score({"scale_g": 1250, "name_contains": ["greek"]}, res) == {"scale": True, "name": True}


def test_score_null_expectations_and_intent_list():
    # scale shows 0 / dashes: no weight expected
    assert score({"scale_g": None}, AIResult.model_validate(ai_result(scale_raw=None))) == {"scale": True}
    assert score({"scale_g": None}, AIResult.model_validate(ai_result(scale_raw="0 g"))) == {"scale": True}
    assert score({"scale_g": None}, AIResult.model_validate(ai_result())) == {"scale": False}  # invented 1250
    assert score({"scale_g": None}, None) == {"scale": False}  # failed call is a miss
    # hidden label value must stay null
    lab = dict(basis="100g", serving_size=None, serving_unit=None, kcal=204, kj=857, protein=9.0, fat=7.8,
               carbs=None)
    res = AIResult.model_validate(ai_result(label=lab))
    assert score({"label": {"kcal": 204, "carbs": None}}, res) == {"label": True}
    assert score({"label": {"kcal": 204, "protein": None}}, res) == {"label": False}
    # several acceptable intents
    assert score({"intent": ["other", "log_food"]}, res) == {"intent": True}
    assert score({"intent": ["other", "unclear"]}, res) == {"intent": False}


def test_parse_models_keeps_non_effort_suffix():
    assert parse_models("gpt-6-luna:low, vendor/m:free,x") == [
        ("gpt-6-luna:low", "gpt-6-luna", "low"), ("vendor/m:free", "vendor/m:free", None), ("x", "x", None)]


def test_prepare_image_shrinks_and_reencodes(tmp_path):
    import base64
    import io

    big = io.BytesIO()
    Image.new("RGBA", (4000, 1000)).save(big, format="PNG")
    out = Image.open(io.BytesIO(base64.b64decode(prepare_image(big.getvalue()))))
    assert out.format == "JPEG" and out.mode == "RGB" and max(out.size) == 2048
