import json

import pytest
from aiohttp import web
from pydantic import BaseModel

from envoy.llm import caila
from envoy.llm.ports import LanguageModel, LanguageModelError, StructuredRequest
from envoy.llm.translator import IntentWire
from tests.support.caila import tool_response
from tests.support.scripted_llm import ScriptedLanguageModel

PROPOSAL = {
    "kind": "propose",
    "values": [{"issue": "place", "value": "cafe"}, {"issue": "time", "value": "10:00"}],
}
REQUEST = StructuredRequest("system", '{"message": "давай в кафе в 10"}', IntentWire, 256)


class LanguageModelContract:
    async def model_for(self, scenario: str, aiohttp_server) -> LanguageModel:
        raise NotImplementedError

    async def test_returns_schema_valid_object(self, aiohttp_server) -> None:
        model = await self.model_for("intent_propose", aiohttp_server)
        result = await model.complete(REQUEST)
        assert isinstance(result, IntentWire)
        assert result.kind == "propose"
        assert {item.issue for item in result.values} == {"time", "place"}

    async def test_invalid_output_raises_language_model_error(self, aiohttp_server) -> None:
        model = await self.model_for("invalid_output", aiohttp_server)
        with pytest.raises(LanguageModelError):
            await model.complete(REQUEST)

    async def test_api_error_raises_language_model_error(self, aiohttp_server) -> None:
        model = await self.model_for("api_error", aiohttp_server)
        with pytest.raises(LanguageModelError):
            await model.complete(REQUEST)


class Maybe(BaseModel):
    kind: str = "maybe"


class TestScriptedLanguageModel(LanguageModelContract):
    async def model_for(self, scenario: str, aiohttp_server) -> LanguageModel:
        match scenario:
            case "intent_propose":
                reply = IntentWire.model_validate(PROPOSAL)
                return ScriptedLanguageModel([(lambda data: True, reply)])
            case "invalid_output":
                return ScriptedLanguageModel([(lambda data: True, Maybe())])
            case _:
                return ScriptedLanguageModel([(lambda data: False, IntentWire(kind="accept"))])


class TestCailaLanguageModel(LanguageModelContract):
    model: caila.CailaLanguageModel | None

    @pytest.fixture(autouse=True)
    async def client(self):
        self.model = None
        try:
            yield
        finally:
            if self.model is not None:
                await self.model.close()

    async def model_for(self, scenario: str, aiohttp_server) -> LanguageModel:
        async def messages(request: web.Request) -> web.Response:
            if scenario == "api_error":
                return web.Response(status=400)
            arguments = PROPOSAL if scenario == "intent_propose" else {"kind": "maybe"}
            return web.json_response(tool_response(json.dumps(arguments)))

        app = web.Application()
        app.router.add_post("/chat/completions", messages)
        endpoint = f"{await aiohttp_server(app)}/chat/completions"
        self.model = caila.CailaLanguageModel(
            "test-key", timeout=5, endpoint=endpoint, model="test-model"
        )
        return self.model
