from typing import Literal

import aiohttp
from pydantic import BaseModel, ValidationError

from envoy.llm.ports import LanguageModelError, StructuredRequest

_ENDPOINT = "https://caila.io/api/openai/v1/chat/completions"
_MODEL = "gigachat-4-37b"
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
    def __init__(self, api_key: str, timeout: float) -> None:
        self._headers = {"Authorization": f"Bearer {api_key}", "X-Mlp-Provider": "sber"}
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._session: aiohttp.ClientSession | None = None

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()

    async def complete[T: BaseModel](self, request: StructuredRequest[T]) -> T:
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=self._timeout)
        parameters = request.schema.model_json_schema()
        parameters["required"] = list(parameters["properties"])
        system = (
            f"{request.system}\n"
            "Return the result using the parse function. "
            "Do not omit a field that has a value in the input. "
            "Use empty lists for absent lists and the schema defaults for unspecified settings. "
            "Never make up missing information."
        )
        body = {
            "model": _MODEL,
            "max_tokens": request.max_tokens,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": request.data},
            ],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": _FUNCTION,
                        "description": "Return the structured result for the requested task.",
                        "parameters": parameters,
                    },
                }
            ],
            "tool_choice": {"type": "function", "function": {"name": _FUNCTION}},
        }
        try:
            async with self._session.post(
                _ENDPOINT, headers=self._headers, json=body, allow_redirects=False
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
