"""AIClient: budget, rate limit, retries, validation, cost accounting. HTTP mocked with respx."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from app import repo
from app.ai import client as client_mod
from app.ai.client import AIClient, AIError, BudgetExceeded, RateLimited
from app.ai.schemas import AIResult, strict_schema
from tests.conftest import U1, result

URL = "https://api.openai.com/v1/chat/completions"


def completion(content: str | None, finish="stop", tin=1000, tout=200) -> httpx.Response:
    return httpx.Response(200, json={
        "choices": [{"message": {"content": content}, "finish_reason": finish}],
        "usage": {"prompt_tokens": tin, "completion_tokens": tout},
    })


VALID = result("show_today").model_dump_json()


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    async def instant(_):
        return None
    monkeypatch.setattr(client_mod.asyncio, "sleep", instant)


@pytest.fixture
def ai_client(settings, conn, http):
    return AIClient(settings, conn, http)


def usage_rows(conn):
    return conn.execute("SELECT * FROM ai_usage ORDER BY id").fetchall()


@respx.mock
async def test_success_records_cost_and_sends_strict_schema(ai_client, conn):
    route = respx.post(URL).mock(return_value=completion(VALID))
    res = await ai_client.extract(["ctx"], ["съел банан"], ["AAAA"], U1)
    assert res.intent == "show_today"
    body = json.loads(route.calls[0].request.content)
    assert body["model"] == "gpt-6-luna" and body["reasoning_effort"] == "medium"
    assert body["response_format"]["json_schema"]["strict"] is True
    assert body["messages"][1]["content"][-1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert route.calls[0].request.headers["Authorization"] == "Bearer test-key"
    row = usage_rows(conn)[0]
    assert row["ok"] == 1 and row["cost_usd"] == pytest.approx(1000 / 1e6 * 0.10 + 200 / 1e6 * 0.50)


@respx.mock
async def test_invalid_output_retried_once(ai_client, conn):
    route = respx.post(URL).mock(side_effect=[completion('{"intent": "nonsense"}'), completion(VALID)])
    res = await ai_client.extract(["ctx"], ["x"], [], U1)
    assert res.intent == "show_today" and route.call_count == 2
    assert [r["ok"] for r in usage_rows(conn)] == [0, 1]


@respx.mock
async def test_invalid_twice_raises(ai_client):
    respx.post(URL).mock(return_value=completion("not json"))
    with pytest.raises(AIError):
        await ai_client.extract(["ctx"], ["x"], [], U1)


@respx.mock
async def test_truncated_output_not_retried(ai_client):
    route = respx.post(URL).mock(return_value=completion("", finish="length"))
    with pytest.raises(AIError, match="truncated"):
        await ai_client.extract(["ctx"], ["x"], [], U1)
    assert route.call_count == 1


@respx.mock
async def test_server_error_retried_then_ok(ai_client):
    route = respx.post(URL).mock(side_effect=[httpx.Response(503), completion(VALID)])
    await ai_client.extract(["ctx"], ["x"], [], U1)
    assert route.call_count == 2


@respx.mock
async def test_client_error_not_retried_and_key_not_leaked(ai_client):
    route = respx.post(URL).mock(return_value=httpx.Response(400, text="bad request"))
    with pytest.raises(AIError) as e:
        await ai_client.extract(["ctx"], ["x"], [], U1)
    assert route.call_count == 1 and "test-key" not in str(e.value)


@respx.mock
async def test_non_json_body_is_ai_error(ai_client):
    respx.post(URL).mock(return_value=httpx.Response(200, text="<html>"))
    with pytest.raises(AIError):
        await ai_client.extract(["ctx"], ["x"], [], U1)


@respx.mock
async def test_budget_exceeded_blocks_without_http(ai_client, conn):
    route = respx.post(URL).mock(return_value=completion(VALID))
    repo.record_ai_usage(conn, U1, "m", "extract", 0, 0, 1.0, True)  # budget is $1 in tests
    with pytest.raises(BudgetExceeded):
        await ai_client.extract(["ctx"], ["x"], [], U1)
    assert route.call_count == 0


@respx.mock
async def test_rate_limit(ai_client, conn, settings):
    route = respx.post(URL).mock(return_value=completion(VALID))
    for _ in range(settings.ai_rate_limit_calls):
        repo.record_ai_usage(conn, U1, "m", "extract", 0, 0, 0.0, True)
    with pytest.raises(RateLimited):
        await ai_client.extract(["ctx"], ["x"], [], U1)
    assert route.call_count == 0


@respx.mock
async def test_usda_choice_outside_candidates_ignored(ai_client):
    respx.post(URL).mock(return_value=completion('{"fdc_id": 999}'))
    assert await ai_client.choose_usda("banana", [(1, "Bananas, raw")], U1) is None


def test_strict_schema_shape():
    schema = strict_schema(AIResult)

    def check(node):
        if isinstance(node, dict):
            if node.get("type") == "object" and "properties" in node:
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])
            assert "default" not in node
            for v in node.values():
                check(v)
        elif isinstance(node, list):
            for v in node:
                check(v)

    check(schema)
