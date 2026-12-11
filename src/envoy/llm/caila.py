import json
from typing import Literal

import aiohttp
import structlog
from pydantic import BaseModel, ValidationError

from envoy.llm.ports import LanguageModelError, StructuredRequest

_FUNCTION = "parse"
CAILA_ROUTE = "/chat/completions"
logger = structlog.get_logger()


def _json_or_text(value: str) -> object:
    try:
        return json.loads(value)
    except ValueError:
        return value


def _model_arguments(response: object) -> object:
    if not isinstance(response, dict):
        return None
    try:
        arguments = response["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"]
        return _json_or_text(arguments) if isinstance(arguments, str) else arguments
    except KeyError, IndexError, TypeError:
        return None


class _Function(BaseModel):
    name: str
    arguments: str


class _ToolCall(BaseModel):
    type: Literal["function"]
    function: _Function


class _Message(BaseModel):
    tool_calls: list[_ToolCall]


class _Choice(BaseModel):
    finish_reason: Literal["tool_calls", "stop"]
    message: _Message


class _Completion(BaseModel):
    choices: list[_Choice]


class CailaLanguageModel:
    def __init__(
        self,
        api_key: str | None,
        timeout: float,
        *,
        endpoint: str = "",
        model: str,
        socket_path: str | None = None,
    ) -> None:
        self._headers = {"Authorization": api_key} if api_key is not None else {}
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._endpoint = endpoint if socket_path is None else f"http://localhost{CAILA_ROUTE}"
        self._socket_path = socket_path
        self._model = model
        self._session: aiohttp.ClientSession | None = None

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()

    async def complete[T: BaseModel](self, request: StructuredRequest[T]) -> T:
        if self._session is None:
            connector = (
                aiohttp.UnixConnector(path=self._socket_path)
                if self._socket_path is not None
                else None
            )
            self._session = aiohttp.ClientSession(timeout=self._timeout, connector=connector)
        system = (
            f"{request.system}\n"
            "Call parse once with the result. Omit optional fields without a known value."
        )
        body = {
            "model": self._model,
            "max_completion_tokens": request.max_tokens,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": request.data},
            ],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": _FUNCTION,
                        "parameters": request.schema.model_json_schema(),
                    },
                }
            ],
            "tool_choice": {"type": "function", "function": {"name": _FUNCTION}},
        }
        try:
            async with self._session.post(
                self._endpoint, headers=self._headers, json=body, allow_redirects=False
            ) as response:
                raw_response = await response.read()
                data = _json_or_text(request.data)
                response_data = _json_or_text(raw_response.decode("utf-8", errors="replace"))
                logger.info(
                    "model_exchange",
                    user_message=(
                        data.get("message", data.get("text")) if isinstance(data, dict) else None
                    ),
                    model_request=body,
                    response_status=response.status,
                    model_response=response_data,
                    extracted=_model_arguments(response_data),
                )
                if response.status != 200:
                    raise LanguageModelError(f"Caila returned HTTP {response.status}")
                completion = _Completion.model_validate_json(raw_response)
        except aiohttp.ClientError, TimeoutError:
            raise LanguageModelError("Caila request failed") from None
        except ValidationError:
            raise LanguageModelError("Caila returned an invalid or incomplete response") from None

        if len(completion.choices) != 1:
            raise LanguageModelError("Caila returned an unexpected number of choices")
        calls = completion.choices[0].message.tool_calls
        if len(calls) != 1 or calls[0].function.name != _FUNCTION:
            raise LanguageModelError("Caila did not return the expected function")
        try:
            return request.schema.model_validate_json(
                calls[0].function.arguments, strict=True, extra="forbid"
            )
        except ValidationError:
            raise LanguageModelError("Caila model output failed validation") from None
