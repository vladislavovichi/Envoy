import sys
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass

from pydantic import ValidationError

from envoy.app.settings import MiniAppConfig
from envoy.background_process import BackgroundProcess

_BOT = BackgroundProcess("bot")
BOT_LOG = _BOT.log_file
bot_lifecycle = _BOT.lifecycle
stop_bot = _BOT.stop


@dataclass(frozen=True)
class BotState:
    pid: str
    miniapp: bool | None
    miniapp_config: MiniAppConfig | None


def start_bot(
    prepare: Callable[[], None] | None,
    *,
    miniapp: MiniAppConfig,
    miniapp_enabled: bool,
    disable_miniapp: bool,
) -> int | None:
    command = [sys.executable, "-u", "-m", "envoy", "up", "bot", "--foreground"]
    if disable_miniapp:
        command.append("--without-miniapp")
    return _BOT.start(
        command,
        prepare=prepare,
        metadata=f"{int(miniapp_enabled)}\n{miniapp.model_dump_json()}\n",
    )


def bot_state() -> BotState | None:
    state = _BOT.state()
    if state is None:
        return None
    pid, _, metadata = state.partition("\n")
    miniapp, _, config_json = metadata.partition("\n")
    config = None
    with suppress(ValidationError):
        config = MiniAppConfig.model_validate_json(config_json)
    return BotState(pid.strip(), {"1": True, "0": False}.get(miniapp.strip()), config)


def bot_status() -> str:
    state = bot_state()
    if state is None:
        return "stopped"
    return f"running (PID {state.pid})" if state.pid else "starting"
