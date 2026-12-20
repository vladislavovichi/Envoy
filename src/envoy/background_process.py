import os
import signal
import subprocess
from collections.abc import Callable, Generator
from contextlib import contextmanager, suppress
from fcntl import LOCK_EX, LOCK_NB, flock
from pathlib import Path
from time import monotonic, sleep


class BackgroundProcess:
    def __init__(self, name: str) -> None:
        self.pid_file = Path(".envoy", f"{name}.pid")
        self.log_file = self.pid_file.with_suffix(".log")

    @contextmanager
    def lifecycle(self) -> Generator[None]:
        self.pid_file.parent.mkdir(mode=0o700, exist_ok=True)
        with self.pid_file.with_suffix(".lock").open("a") as lock:
            flock(lock, LOCK_EX)
            yield

    def start(
        self,
        command: list[str],
        *,
        prepare: Callable[[], None] | None = None,
        metadata: str = "",
    ) -> int | None:
        with self.pid_file.open("a+") as state:
            try:
                flock(state, LOCK_EX | LOCK_NB)
            except BlockingIOError:
                return None
            state.truncate(0)
            if prepare is not None:
                prepare()
            with self.log_file.open("ab") as log:
                process = subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    pass_fds=(state.fileno(),),
                )
            state.write(f"{process.pid}\n{metadata}")
            return process.pid

    def stop(self, *, timeout: float = 30) -> None:
        try:
            state = self.pid_file.open()
        except FileNotFoundError:
            return

        with state:
            deadline = monotonic() + timeout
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
                            raise ValueError(f"Invalid PID in {self.pid_file}.")
                        with suppress(ProcessLookupError):
                            os.kill(int(pid), signal.SIGTERM)
                        signaled = True
                if monotonic() >= deadline:
                    raise TimeoutError(f"Timed out waiting for {self.pid_file.stem} to stop.")
                sleep(0.05)

    def state(self) -> str | None:
        try:
            with self.pid_file.open() as state:
                try:
                    flock(state, LOCK_EX | LOCK_NB)
                except BlockingIOError:
                    return state.read()
        except FileNotFoundError:
            pass
        return None
