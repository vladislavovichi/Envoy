from collections.abc import Mapping, MutableMapping
from traceback import walk_tb
from typing import Any

import structlog
from pydantic import SecretStr
from structlog.typing import ExcInfo

from envoy.security.payment import CARD_LABEL, TON_LABEL, payment_spans

PRIVATE_FIELDS = frozenset(
    {
        "reservation",
        "weights",
        "opponent_model",
        "mandate",
        "utility",
        "private_key",
        "token",
        "bot_token",
        "agent_key",
        "master_key",
        "database_url",
        "test_database_url",
        "postgres_password",
        "postgres_user",
        "password",
        "secret_token",
        "caila_api_key",
        "api_key",
    }
)
LOG_LABELS = {CARD_LABEL: "[card]", TON_LABEL: "[ton]"}


def mask_cards(value: str) -> str:
    pieces: list[str] = []
    offset = 0
    for start, end, label in payment_spans(value):
        pieces.extend([value[offset:start], LOG_LABELS[label]])
        offset = end
    return "".join(pieces) + value[offset:]


def redact(value: Any, private_fields: frozenset[str]) -> Any:
    if isinstance(value, SecretStr):
        return "***"
    if isinstance(value, Mapping):
        return {
            key: (
                "***"
                if str(key).lower().removeprefix("envoy_") in private_fields
                else redact(item, private_fields)
            )
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact(item, private_fields) for item in value]
    if isinstance(value, str):
        return mask_cards(value)
    return value


def _exception_location(exc_info: ExcInfo) -> dict[str, Any]:
    frames = [
        f"{frame.f_globals.get('__name__')}.{frame.f_code.co_qualname}:{line}"
        for frame, line in walk_tb(exc_info[2])
    ]
    return {"type": exc_info[0].__name__, "frames": frames}


def configure_logging(private_fields: frozenset[str] = frozenset()) -> None:
    fields = PRIVATE_FIELDS | private_fields

    def processor(logger: Any, method: str, event: MutableMapping[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = redact(event, fields)
        return result

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.ExceptionRenderer(_exception_location),
            processor,
            structlog.processors.JSONRenderer(),
        ],
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=False,
    )
