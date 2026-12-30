from pathlib import Path
from urllib.parse import quote

from envoy.persistence.local_compose import LocalComposeService


class LocalRedis(LocalComposeService):
    def __init__(self, directory: Path, password: str) -> None:
        super().__init__(directory, "redis", "redis", password)

    def start(self, *, restart: bool = False) -> str:
        if restart:
            self.stop()
        self._run(
            "up", "--wait", "--wait-timeout", "60", "redis", action="starting Redis", timeout=180
        )
        binding = self._run("port", "redis", "6379", action="reading the Redis port").strip()
        host, _, port = binding.rpartition(":")
        if host != "127.0.0.1" or not port.isdecimal():
            raise ValueError("Docker Compose did not publish Redis on 127.0.0.1.")
        return f"redis://:{quote(self._password, safe='')}@{host}:{port}/0"

    def stop(self) -> None:
        self._run("stop", "redis", action="stopping Redis")

    def remove(self) -> None:
        self._run("down", "--volumes", action="removing local Redis")

    def status(self) -> str:
        status = self._run(
            "ps", "--all", "--format", "{{.Status}}", "redis", action="checking Redis"
        )
        return status.strip() or "stopped (no container)"

    def logs(self) -> str:
        return self._run(
            "logs", "--no-color", "--tail", "100", "redis", action="reading Redis logs"
        )
