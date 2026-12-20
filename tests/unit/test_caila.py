import json
from datetime import UTC, datetime
from errno import ECONNREFUSED

import aiohttp
import pytest
from aiohttp import web
from structlog.testing import capture_logs

from envoy.app.bootstrap import build_application
from envoy.app.settings import Settings
from envoy.domain.intent import AcceptIntent
from envoy.llm import caila
from envoy.llm.ports import LanguageModelError, StructuredRequest
from envoy.llm.translator import IntentWire, LlmTranslator
from tests.support.caila import tool_response

NOW = datetime(2026, 12, 2, 12, tzinfo=UTC)


def settings(**values):
    return Settings(
        _env_file=None,
        agent_key="11" * 32,
        master_key="22" * 32,
        **values,
    )


@pytest.fixture
async def caila_route(aiohttp_server):
    payload = None
    requests = []

    def reply(response):
        nonlocal payload
        payload = response
        return requests

    async def complete(request):
        requests.append((request.headers, await request.json()))
        return web.json_response(payload)

    app = web.Application()
    path = "/api/openai/v1/chat/completions"
    app.router.add_post(path, complete)
    endpoint = f"{await aiohttp_server(app)}{path}"
    llm = caila.CailaLanguageModel("test-key", timeout=5, endpoint=endpoint, model="test-model")
    try:
        yield llm, reply
    finally:
        await llm.close()


def test_application_requires_caila_api_key(monkeypatch) -> None:
    monkeypatch.delenv("ENVOY_CAILA_API_KEY", raising=False)
    with pytest.raises(ValueError, match="ENVOY_CAILA_API_KEY is required"):
        build_application(settings())


@pytest.mark.asyncio
async def test_caila_route_builds_a_mandate_from_validated_tool_arguments(caila_route) -> None:
    model, reply = caila_route
    payload = {
        "template": "meeting",
        "time_slots": ["2026-12-03T18:00:00+03:00"],
        "places": ["Площадь Восстания"],
    }
    requests = reply(tool_response(json.dumps(payload)))
    mandate = await LlmTranslator(model).draft_mandate(
        "Завтра в 18:00 на Площади Восстания", NOW, "Europe/Moscow"
    )
    assert mandate.template == "meeting"
    [(headers, body)] = requests
    assert headers["Authorization"] == "test-key"
    assert "X-Mlp-Provider" not in headers
    assert body["model"] == "test-model"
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
async def test_caila_translates_acceptance_from_a_counterpart(caila_route) -> None:
    model, reply = caila_route
    reply(tool_response('{"kind":"accept"}'))
    intent = await LlmTranslator(model).parse_intent("Да, согласен", [], NOW, "Europe/Moscow")
    assert isinstance(intent, AcceptIntent)


async def test_caila_retries_connection_refused_before_sending(caila_route, monkeypatch) -> None:
    model, reply = caila_route
    requests = reply(tool_response('{"kind":"accept"}'))
    connect = aiohttp.TCPConnector.connect
    attempts = 0

    async def flaky_connect(self, req, *args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise aiohttp.ClientConnectorError(req.connection_key, OSError(ECONNREFUSED, "refused"))
        return await connect(self, req, *args, **kwargs)

    monkeypatch.setattr(aiohttp.TCPConnector, "connect", flaky_connect)
    assert (
        await model.complete(StructuredRequest("Parse intent", "Да", IntentWire, 2048))
    ).kind == ("accept")
    assert attempts == 2
    assert len(requests) == 1


async def test_caila_logs_prompt_response_and_reported_usage(caila_route) -> None:
    model, reply = caila_route
    response = tool_response('{"kind":"accept"}')
    response["usage"] = {
        "prompt_tokens": 13,
        "completion_tokens": 7,
        "prompt_tokens_details": {"cached_tokens": 0},
        "completion_tokens_details": {"reasoning_tokens": 2},
    }
    requests = reply(response)
    with capture_logs() as logs:
        await model.complete(StructuredRequest("Parse intent", "Да", IntentWire, 2048))

    [exchange] = logs
    assert exchange["event"] == "model_exchange"
    assert exchange["operation"] == "IntentWire"
    assert exchange["model_request"] == requests[0][1]
    assert exchange["model_request"]["messages"][0]["content"].startswith("Parse intent")
    assert exchange["model_response"] == response
    assert exchange["extracted"] == {"kind": "accept"}
    assert exchange["response_status"] == 200
    assert exchange["outcome"] == "ok"
    assert exchange["duration_ms"] >= 0
    assert exchange["request_bytes"] == int(requests[0][0]["Content-Length"])
    assert exchange["response_bytes"] > 0
    assert exchange["prompt_tokens"] == 13
    assert exchange["completion_tokens"] == 7
    assert exchange["total_tokens"] == 20
    assert exchange["cached_prompt_tokens"] == 0
    assert exchange["reasoning_tokens"] == 2
    assert "test-key" not in repr(exchange)


async def test_caila_logs_request_even_if_it_times_out(caila_route, monkeypatch) -> None:
    model, _ = caila_route

    def timeout(*args, **kwargs):
        raise TimeoutError

    monkeypatch.setattr("aiohttp.ClientSession.post", timeout)
    with capture_logs() as logs, pytest.raises(LanguageModelError, match="Caila request failed"):
        await model.complete(StructuredRequest("Parse intent", "Да", IntentWire, 2048))

    failure, exchange = logs
    assert failure == {
        "event": "model_exchange_failed",
        "log_level": "warning",
        "model": exchange["model"],
        "operation": "IntentWire",
        "outcome": "timeout",
        "error": "TimeoutError",
        "duration_ms": exchange["duration_ms"],
        "response_status": None,
    }
    assert exchange["model_request"]["messages"][1]["content"] == "Да"
    assert exchange["outcome"] == "timeout"
    assert exchange["error"] == "TimeoutError"
    assert exchange["response_status"] is None
    assert exchange["model_response"] is None
    assert exchange["total_tokens"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("arguments", "name", "error"),
    [
        ('{"kind":"buy"}', "parse", "failed validation"),
        ('{"kind":"accept"}', "execute", "expected function"),
    ],
)
async def test_caila_rejects_unusable_tool_arguments(arguments, name, error, caila_route) -> None:
    model, reply = caila_route
    reply(tool_response(arguments, name=name))
    with capture_logs() as logs, pytest.raises(LanguageModelError, match=error):
        await model.complete(StructuredRequest("Parse intent", "Да", IntentWire, 2048))

    failure, exchange = logs
    assert failure["outcome"] == "invalid_response"
    assert failure["error"] == exchange["error"]
    assert exchange["outcome"] == "invalid_response"
    assert error in exchange["error"]
