import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping
from time import perf_counter
from typing import Literal

import aiohttp
import structlog
from pydantic import BaseModel, ValidationError

from envoy.llm.caila_upstream import CIRCUIT_OPEN, CailaCircuitOpen, CailaUpstream, caila_timeout
from envoy.llm.ports import LanguageModelError, StructuredRequest
from envoy.observability.metrics import record_operation

_FUNCTION = "parse"
CAILA_ROUTE = "/chat/completions"
CAILA_ERROR_HEADER = "X-Envoy-Caila-Error"
CAILA_PROVIDER_HEADER = "X-Mlp-Provider"
logger = structlog.get_logger()


def caila_headers(api_key: str | None, provider: str | None) -> dict[str, str]:
    headers = {}
    if provider is not None:
        headers[CAILA_PROVIDER_HEADER] = provider
    if api_key is not None:
        headers["Authorization"] = (
            f"Bearer {api_key}"
            if provider is not None and not api_key.lower().startswith("bearer ")
            else api_key
        )
    return headers


def _json_or_text(value: str) -> object:
    try:
        return json.loads(value)
    except ValueError, RecursionError:
        return value


def _model_arguments(response: object) -> object:
    if not isinstance(response, dict):
        return None
    try:
        arguments = response["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"]
        return _json_or_text(arguments) if isinstance(arguments, str) else arguments
    except KeyError, IndexError, TypeError:
        return None


def token_counts(response: object) -> dict[str, int | None]:
    usage = response.get("usage") if isinstance(response, dict) else None
    usage = usage if isinstance(usage, dict) else {}

    def count(value: object) -> int | None:
        return value if type(value) is int and 0 <= value < 2**53 else None

    prompt = count(usage.get("prompt_tokens"))
    completion = count(usage.get("completion_tokens"))
    total = count(usage.get("total_tokens"))
    if total is None and prompt is not None and completion is not None:
        total = prompt + completion
    prompt_details = usage.get("prompt_tokens_details")
    completion_details = usage.get("completion_tokens_details")
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
        "cached_prompt_tokens": (
            count(prompt_details.get("cached_tokens")) if isinstance(prompt_details, dict) else None
        ),
        "reasoning_tokens": (
            count(completion_details.get("reasoning_tokens"))
            if isinstance(completion_details, dict)
            else None
        ),
    }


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
        select_model: Callable[[], Awaitable[str]] | None = None,
        providers: Mapping[str, str | None] | None = None,
    ) -> None:
        self._api_key = api_key if socket_path is None else None
        self._timeout = caila_timeout(timeout)
        self._endpoint = endpoint if socket_path is None else f"http://localhost{CAILA_ROUTE}"
        self._socket_path = socket_path
        self._model = model
        self._select_model = select_model
        self._providers = dict(providers or {})
        self._upstream = CailaUpstream(timeout) if socket_path is None else None
        self._provider_upstreams = (
            {provider: CailaUpstream(timeout) for provider in self._providers.values() if provider}
            if self._upstream is not None
            else {}
        )
        self._session: aiohttp.ClientSession | None = None

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()

    async def complete[T: BaseModel](self, request: StructuredRequest[T]) -> T:
        model = self._model if self._select_model is None else await self._select_model()
        provider = self._providers.get(model)
        headers = caila_headers(self._api_key, provider)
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
            "model": model,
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
        data = _json_or_text(request.data)
        started = perf_counter()
        status = None
        response_data = None
        request_bytes = None
        response_bytes = None
        outcome = "error"
        error = None
        try:
            payload = aiohttp.payload.JsonPayload(body)
            request_bytes = payload.size
            upstream = self._provider_upstreams.get(provider) if provider is not None else None
            upstream = upstream or self._upstream
            exchange = (
                self._session.post(
                    self._endpoint, headers=headers, data=payload, allow_redirects=False
                )
                if upstream is None
                else upstream.post(self._session, self._endpoint, headers=headers, data=payload)
            )
            async with exchange as response:
                status = response.status
                raw_response = await response.read()
                response_bytes = len(raw_response)
                response_data = _json_or_text(raw_response.decode("utf-8", errors="replace"))
                if self._socket_path is not None:
                    error = response.headers.get(CAILA_ERROR_HEADER)
            if status != 200:
                if error == CIRCUIT_OPEN:
                    outcome = CIRCUIT_OPEN
                elif error is None:
                    outcome = "http_error"
                else:
                    outcome = "timeout" if error == "timeout" else "transport_error"
                raise LanguageModelError(f"Caila returned HTTP {status}")
            outcome = "invalid_response"
            completion = _Completion.model_validate_json(raw_response)
            if len(completion.choices) != 1:
                raise LanguageModelError("Caila returned an unexpected number of choices")
            calls = completion.choices[0].message.tool_calls
            if len(calls) != 1 or calls[0].function.name != _FUNCTION:
                raise LanguageModelError("Caila did not return the expected function")
            try:
                parsed = request.schema.model_validate_json(
                    calls[0].function.arguments, strict=True, extra="forbid"
                )
            except ValidationError:
                raise LanguageModelError("Caila model output failed validation") from None
            outcome = "ok"
            return parsed
        except CailaCircuitOpen:
            outcome = error = CIRCUIT_OPEN
            raise LanguageModelError("Caila is temporarily unavailable") from None
        except (aiohttp.ClientError, TimeoutError) as exc:
            outcome = "timeout" if isinstance(exc, TimeoutError) else "transport_error"
            error = type(exc).__name__
            raise LanguageModelError("Caila request failed") from None
        except ValidationError:
            error = "Caila returned an invalid or incomplete response"
            raise LanguageModelError(error) from None
        except LanguageModelError as exc:
            if error is None:
                error = str(exc)
            raise
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except Exception as exc:
            error = type(exc).__name__
            raise
        finally:
            duration = perf_counter() - started
            record_operation("llm", "caila_exchange", outcome, duration)
            diagnostics = dict(
                model=model,
                operation=request.schema.__name__,
                outcome=outcome,
                error=error,
                duration_ms=round(duration * 1000, 3),
                response_status=status,
            )
            if outcome not in ("ok", "cancelled"):
                logger.warning("model_exchange_failed", **diagnostics)
            logger.info(
                "model_exchange",
                **diagnostics,
                user_message=(
                    data.get("message", data.get("text")) if isinstance(data, dict) else None
                ),
                model_request=body,
                request_bytes=request_bytes,
                response_bytes=response_bytes,
                model_response=response_data,
                extracted=_model_arguments(response_data),
                **token_counts(response_data),
            )
