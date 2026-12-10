import os
import signal
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from fcntl import LOCK_EX, LOCK_NB, flock
from pathlib import Path
from time import monotonic, sleep

from pydantic import ValidationError

from envoy.app.settings import MiniAppConfig

BOT_PID = Path(".envoy/bot.pid")
BOT_LOG = Path(".envoy/bot.log")


@dataclass(frozen=True)
class BotState:
    pid: str
    miniapp: bool | None
    miniapp_config: MiniAppConfig | None


@contextmanager
def bot_lifecycle() -> Iterator[None]:
    BOT_PID.parent.mkdir(mode=0o700, exist_ok=True)
    with BOT_PID.with_suffix(".lock").open("a") as lock:
        flock(lock, LOCK_EX)
        yield


def start_bot(
    prepare: Callable[[], None],
    *,
    miniapp: MiniAppConfig,
    miniapp_enabled: bool,
    disable_miniapp: bool,
) -> int | None:
    BOT_PID.parent.mkdir(mode=0o700, exist_ok=True)
    with BOT_PID.open("a+") as state:
        try:
            flock(state, LOCK_EX | LOCK_NB)
        except BlockingIOError:
            return None
        state.truncate(0)
        prepare()
        command = [sys.executable, "-u", "-m", "envoy", "run", "--foreground"]
        if disable_miniapp:
            command.append("--without-miniapp")
        with BOT_LOG.open("ab") as log:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                pass_fds=(state.fileno(),),
            )
        state.write(f"{process.pid}\n{int(miniapp_enabled)}\n{miniapp.model_dump_json()}\n")
        return process.pid


def stop_bot() -> None:
    try:
        state = BOT_PID.open()
    except FileNotFoundError:
        return

    with state:
        deadline = monotonic() + 30
        signaled = False
        while True:
            try:
                flock(state, LOCK_EX | LOCK_NB)
            except BlockingIOError:
                pass
            else:
                return

            if not signaled:
                state.seek(0)
                pid = state.readline().strip()
                if pid:
                    if not pid.isascii() or not pid.isdecimal() or int(pid) <= 1:
                        raise ValueError("Invalid bot PID in .envoy/bot.pid.")
                    with suppress(ProcessLookupError):
                        os.kill(int(pid), signal.SIGTERM)
                    signaled = True
            if monotonic() >= deadline:
                raise TimeoutError("Timed out waiting for the bot to stop.")
            sleep(0.05)


def bot_state() -> BotState | None:
    try:
        with BOT_PID.open() as state:
            try:
                flock(state, LOCK_EX | LOCK_NB)
            except BlockingIOError:
                pid = state.readline().strip()
                miniapp = state.readline().strip()
                config = None
                with suppress(ValidationError):
                    config = MiniAppConfig.model_validate_json(state.readline())
                return BotState(pid, {"1": True, "0": False}.get(miniapp), config)
    except FileNotFoundError:
        pass
    return None


def bot_status() -> str:
    state = bot_state()
    if state is None:
        return "stopped"
    return f"running (PID {state.pid})" if state.pid else "starting"
