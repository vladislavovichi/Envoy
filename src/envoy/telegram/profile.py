import tomllib
from importlib.resources import files
from pathlib import Path
from typing import Annotated

import structlog
from pydantic import BaseModel, ConfigDict, Field

logger = structlog.get_logger()


class TelegramProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    description: Annotated[str, Field(min_length=1, max_length=512)]
    menu_text: Annotated[str, Field(min_length=1)]
    commands: dict[str, Annotated[str, Field(min_length=1, max_length=256)]]


def load_profile() -> TelegramProfile | None:
    path = Path("envoy.telegram.toml")
    try:
        source = files("envoy.telegram").joinpath(path.name)
        if path.exists():
            source = path
        elif not source.is_file():
            source = Path(__file__).resolve().parents[3] / path
        return TelegramProfile.model_validate(tomllib.loads(source.read_text("utf-8")))
    except (OSError, ValueError) as exc:
        logger.warning("telegram_profile_invalid", path=path.name, error=type(exc).__name__)
        return None
