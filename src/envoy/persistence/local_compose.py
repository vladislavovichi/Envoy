import os
import subprocess
from pathlib import Path

from envoy.local_docker import compose_project


class LocalComposeService:
    def __init__(self, directory: Path, service: str, project_name: str, password: str) -> None:
        self._password = password
        self._service = service
        project = compose_project(directory, project_name)
        self._compose = [
            "docker",
            "compose",
            "--env-file",
            os.devnull,
            "--project-name",
            project,
            "-f",
            str(Path(__file__).with_name(f"{service}.compose.yaml")),
        ]

    def _run(self, *args: str, action: str, timeout: int = 30) -> str:
        env = os.environ | {f"ENVOY_LOCAL_{self._service.upper()}_PASSWORD": self._password}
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
