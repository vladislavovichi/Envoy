from typing import Literal

import aiohttp
from pydantic import BaseModel, ValidationError

from envoy.llm.ports import LanguageModelError, StructuredRequest

_FUNCTION = "parse"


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
    def __init__(self, api_key: str, timeout: float, *, endpoint: str, model: str) -> None:
        self._headers = {"Authorization": api_key}
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._endpoint = endpoint
        self._model = model
        self._session: aiohttp.ClientSession | None = None

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()

    async def complete[T: BaseModel](self, request: StructuredRequest[T]) -> T:
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=self._timeout)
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
                if response.status != 200:
                    raise LanguageModelError(f"Caila returned HTTP {response.status}")
                completion = _Completion.model_validate_json(await response.read())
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
