import os
import subprocess
from hashlib import sha256
from pathlib import Path

from dotenv import dotenv_values


class LocalLogs:
    def __init__(self, directory: Path) -> None:
        directory = directory.resolve()
        self._project = f"envoy-logs-{sha256(os.fsencode(directory)).hexdigest()[:16]}"
        self._log_dir = directory / ".envoy"
        settings = dotenv_values(directory / ".env", interpolate=False) | os.environ
        self._loki_port = settings.get("ENVOY_LOKI_PORT") or "3100"
        self._grafana_port = settings.get("GRAFANA_PORT") or "8081"
        self._grafana_password = settings.get("GRAFANA_ADMIN_PASSWORD") or ""
        self._grafana_url = (
            settings.get("GRAFANA_ROOT_URL") or f"http://localhost:{self._grafana_port}/"
        )

    @property
    def grafana_configured(self) -> bool:
        return bool(self._grafana_password)

    def _run(self, *args: str, grafana: bool = False) -> str:
        project = f"{self._project}-grafana" if grafana else self._project
        filename = "grafana.compose.yaml" if grafana else "logging.compose.yaml"
        command = [
            "docker",
            "compose",
            "--env-file",
            os.devnull,
            "--project-name",
            project,
            "-f",
            str(Path(__file__).with_name(filename)),
            *args,
        ]
        env = os.environ | {
            "ENVOY_LOG_DIR": str(self._log_dir),
            "ENVOY_LOKI_PORT": self._loki_port,
        }
        if grafana:
            env |= {
                "ENVOY_LOKI_NETWORK": f"{self._project}_default",
                "GRAFANA_ADMIN_PASSWORD": self._grafana_password,
                "GRAFANA_PORT": self._grafana_port,
                "GRAFANA_ROOT_URL": self._grafana_url,
                "GRAFANA_COOKIE_SECURE": str(self._grafana_url.startswith("https://")).lower(),
            }
        try:
            return subprocess.run(
                command,
                env=env,
                capture_output=True,
                text=True,
                check=True,
                timeout=180,
            ).stdout
        except FileNotFoundError:
            raise ValueError("Docker Compose is unavailable.") from None
        except subprocess.TimeoutExpired:
            raise ValueError("Docker Compose timed out.") from None
        except subprocess.CalledProcessError as exc:
            detail = exc.stderr.strip()
            if grafana and self._grafana_password:
                detail = detail.replace(self._grafana_password, "***")
            raise ValueError(f"Docker Compose failed: {detail}") from None

    def start(self) -> None:
        self._log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._run("up", "-d", "--remove-orphans")

    def start_grafana(self, *, restarting: bool = False) -> None:
        if not self.grafana_configured:
            raise ValueError("Set GRAFANA_ADMIN_PASSWORD in .env or in the environment.")
        if restarting:
            self.stop(grafana=True)
        self.start()
        self._run("up", "--wait", "--wait-timeout", "90", grafana=True)

    def stop(self, *, volumes: bool = False, grafana: bool = False) -> None:
        self._run(*(("down", "--volumes") if volumes else ("stop",)), grafana=grafana)

    def grafana_status(self) -> str:
        status = self._run("ps", "--all", "--format", "{{.Status}}", grafana=True)
        return status.strip() or "stopped (no container)"

    def grafana_logs(self) -> str:
        return self._run("logs", "--no-color", "--tail", "100", grafana=True)
