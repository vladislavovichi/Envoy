import os
import subprocess
from hashlib import sha256
from pathlib import Path


class LocalLogs:
    def __init__(self, directory: Path) -> None:
        directory = directory.resolve()
        project = f"envoy-logs-{sha256(os.fsencode(directory)).hexdigest()[:16]}"
        self._log_dir = directory / ".envoy"
        self._compose = [
            "docker",
            "compose",
            "--env-file",
            os.devnull,
            "--project-name",
            project,
            "-f",
            str(Path(__file__).with_name("logging.compose.yaml")),
        ]

    def _run(self, *args: str) -> None:
        try:
            subprocess.run(
                [*self._compose, *args],
                env=os.environ | {"ENVOY_LOG_DIR": str(self._log_dir)},
                capture_output=True,
                text=True,
                check=True,
                timeout=180,
            )
        except FileNotFoundError:
            raise ValueError("Docker Compose is unavailable.") from None
        except subprocess.TimeoutExpired:
            raise ValueError("Docker Compose timed out.") from None
        except subprocess.CalledProcessError as exc:
            raise ValueError(f"Docker Compose failed: {exc.stderr.strip()}") from None

    def start(self) -> None:
        self._log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._run("up", "-d", "--remove-orphans")

    def stop(self) -> None:
        self._run("stop")
