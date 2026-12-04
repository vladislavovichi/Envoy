import subprocess
import sys
from collections.abc import Callable
from fcntl import LOCK_EX, LOCK_NB, flock
from pathlib import Path

BOT_PID = Path(".envoy/bot.pid")
BOT_LOG = Path(".envoy/bot.log")


def start_bot(prepare: Callable[[], None]) -> int | None:
    BOT_PID.parent.mkdir(mode=0o700, exist_ok=True)
    with BOT_PID.open("a+") as state:
        try:
            flock(state, LOCK_EX | LOCK_NB)
        except BlockingIOError:
            return None
        state.truncate(0)
        prepare()
        with BOT_LOG.open("ab") as log:
            process = subprocess.Popen(
                [sys.executable, "-u", "-m", "envoy", "run", "--foreground"],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                pass_fds=(state.fileno(),),
            )
        state.write(f"{process.pid}\n")
        return process.pid


def bot_status() -> str:
    try:
        with BOT_PID.open() as state:
            try:
                flock(state, LOCK_EX | LOCK_NB)
            except BlockingIOError:
                pid = state.read().strip()
                return f"running (PID {pid})" if pid else "starting"
    except FileNotFoundError:
        pass
    return "stopped"
