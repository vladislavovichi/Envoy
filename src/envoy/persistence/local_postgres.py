import os
import subprocess
from hashlib import sha256
from pathlib import Path

from sqlalchemy import URL


class LocalPostgres:
    def __init__(self, directory: Path, password: str) -> None:
        self._password = password
        project = f"envoy-db-{sha256(os.fsencode(directory)).hexdigest()[:16]}"
        self._compose = [
            "docker",
            "compose",
            "--env-file",
            os.devnull,
            "--project-name",
            project,
            "-f",
            str(Path(__file__).with_name("postgres.compose.yaml")),
        ]

    def _run(self, *args: str, action: str, timeout: int = 30) -> str:
        env = os.environ | {"ENVOY_LOCAL_POSTGRES_PASSWORD": self._password}
        try:
            return subprocess.run(
                [*self._compose, *args],
                env=env,
                capture_output=True,
                text=True,
                check=True,
                timeout=timeout,
            ).stdout
        except FileNotFoundError:
            raise ValueError("Install and start Docker with the Compose plugin.") from None
        except subprocess.TimeoutExpired:
            raise ValueError(f"Docker Compose timed out while {action}.") from None
        except subprocess.CalledProcessError as exc:
            detail = exc.stderr.strip()
            if self._password:
                detail = detail.replace(self._password, "***")
            raise ValueError(f"Docker Compose failed while {action}.\n{detail}") from None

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
