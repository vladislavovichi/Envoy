import json
from datetime import UTC, datetime

import pytest
from aiohttp import web
from pydantic import ValidationError

from envoy.app.bootstrap import default_registries
from envoy.app.settings import Settings
from envoy.domain.intent import AcceptIntent
from envoy.llm import caila
from envoy.llm.ports import LanguageModelError, StructuredRequest
from envoy.llm.translator import IntentWire, LlmTranslator

NOW = datetime(2026, 12, 2, 12, tzinfo=UTC)


def settings(**values):
    return Settings(
        _env_file=None,
        agent_key="11" * 32,
        master_key="22" * 32,
        llm="caila",
        **values,
    )


def response(arguments: str, *, name: str = "parse") -> dict:
    return {
        "choices": [
            {
                "finish_reason": "tool_calls",
                "message": {
                    "tool_calls": [
                        {"type": "function", "function": {"name": name, "arguments": arguments}}
                    ]
                },
            }
        ]
    }


@pytest.fixture
async def caila_route(aiohttp_server, monkeypatch):
    async def start(payload):
        requests = []

        async def complete(request):
            requests.append((request.headers, await request.json()))
            return web.json_response(payload)

        app = web.Application()
        path = "/api/adapters/openai/chat/completions"
        app.router.add_post(path, complete)
        origin = await aiohttp_server(app)
        monkeypatch.setattr(caila, "_ENDPOINT", f"{origin}{path}")
        return requests

    return start


@pytest.fixture
async def model():
    resources = []
    llm = default_registries().models.create(
        "caila", settings=settings(caila_api_key="test-key"), resources=resources
    )
    try:
        yield llm
    finally:
        for close in resources:
            await close()


def test_caila_requires_its_own_api_key(monkeypatch) -> None:
    monkeypatch.delenv("ENVOY_CAILA_API_KEY", raising=False)
    with pytest.raises(ValidationError, match="ENVOY_CAILA_API_KEY is required"):
        settings()


@pytest.mark.asyncio
async def test_caila_route_builds_a_mandate_from_validated_tool_arguments(
    caila_route, model
) -> None:
    payload = {
        "template": "meeting",
        "time_slots": ["2026-12-03T18:00:00+03:00"],
        "places": ["Площадь Восстания"],
    }
    requests = await caila_route(response(json.dumps(payload)))
    mandate = await LlmTranslator(model).draft_mandate(
        "Завтра в 18:00 на Площади Восстания", NOW, "Europe/Moscow"
    )
    assert mandate.template == "meeting"
    [(headers, body)] = requests
    assert headers["Authorization"] == "test-key"
    assert "X-Mlp-Provider" not in headers
    assert body["model"] == "deepseek-v4.1-flash"
    assert body["max_completion_tokens"] > 0
    assert body["tool_choice"] == {"type": "function", "function": {"name": "parse"}}
    parameters = body["tools"][0]["function"]["parameters"]
    assert parameters["required"] == ["template"]
    assert parameters["properties"]["max_rounds"]["default"] == 6
    system, data = body["messages"]
    assert system["role"] == "system"
    assert data["role"] == "user"
    assert json.loads(data["content"])["text"] == "Завтра в 18:00 на Площади Восстания"


@pytest.mark.asyncio
async def test_caila_translates_acceptance_from_a_counterpart(caila_route, model) -> None:
    await caila_route(response('{"kind":"accept"}'))
    intent = await LlmTranslator(model).parse_intent("Да, согласен", [], NOW, "Europe/Moscow")
    assert isinstance(intent, AcceptIntent)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("arguments", "name", "error"),
    [
        ('{"kind":"buy"}', "parse", "failed validation"),
        ('{"kind":"accept"}', "execute", "expected function"),
    ],
)
async def test_caila_rejects_unusable_tool_arguments(
    arguments, name, error, caila_route, model
) -> None:
    await caila_route(response(arguments, name=name))
    with pytest.raises(LanguageModelError, match=error):
        await model.complete(StructuredRequest("Parse intent", "Да", IntentWire, 2048))
