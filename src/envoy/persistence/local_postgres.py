from pathlib import Path

from sqlalchemy import URL

from envoy.persistence.local_compose import LocalComposeService


class LocalPostgres(LocalComposeService):
    def __init__(self, directory: Path, password: str) -> None:
        super().__init__(directory, "postgres", "db", password)

    def start(self) -> str:
        self._run(
            "up",
            "--wait",
            "--wait-timeout",
            "120",
            "postgres",
            action="starting PostgreSQL",
            timeout=300,
        )
        binding = self._run(
            "port", "postgres", "5432", action="reading the PostgreSQL port"
        ).strip()
        host, _, port = binding.rpartition(":")
        if host != "127.0.0.1" or not port.isdecimal():
            raise ValueError("Docker Compose did not publish PostgreSQL on 127.0.0.1.")
        return URL.create(
            "postgresql+asyncpg",
            username="envoy",
            password=self._password,
            host=host,
            port=int(port),
            database="envoy",
        ).render_as_string(hide_password=False)

    def stop(self, *, volumes: bool = False) -> None:
        if volumes:
            self._run("down", "--volumes", action="removing the local PostgreSQL volume")
        else:
            self._run("stop", "postgres", action="stopping PostgreSQL")

    def status(self) -> str:
        status = self._run(
            "ps", "--all", "--format", "{{.Status}}", "postgres", action="checking PostgreSQL"
        )
        return status.strip() or "stopped (no container)"

    def logs(self) -> str:
        return self._run(
            "logs", "--no-color", "--tail", "100", "postgres", action="reading PostgreSQL logs"
        )
