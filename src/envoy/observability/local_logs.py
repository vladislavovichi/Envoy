import os
import subprocess
from hashlib import sha256
from pathlib import Path
from string import Template

from dotenv import dotenv_values
from pydantic_settings import TomlConfigSettingsSource

from envoy.app.settings import GRAFANA_METRICS_PORTS, CailaSettings, MetricsConfig
from envoy.local_docker import compose_project


def _compose_configs(service: str, **contents: str) -> dict[str, str]:
    prefix = f"ENVOY_{service.upper()}_CONFIG"
    fingerprint = sha256("\0".join(contents.values()).encode()).hexdigest()
    return {f"{prefix}_{name}": content for name, content in contents.items()} | {
        f"{prefix}_HASH": fingerprint,
    }


class LocalLogs:
    def __init__(self, directory: Path) -> None:
        directory = directory.resolve()
        self._project = compose_project(directory, "logs")
        self._settings_file = directory / "envoy.toml"
        self._log_dir = directory / ".envoy"
        settings = dotenv_values(directory / ".env", interpolate=False) | os.environ
        self._loki_port = settings.get("ENVOY_LOKI_PORT") or "3100"
        self._grafana_port = settings.get("GRAFANA_PORT") or "8081"
        self._grafana_auth_proxy = settings.get("GRAFANA_AUTH_PROXY_ENABLED") or "false"
        self._grafana_password = settings.get("GRAFANA_ADMIN_PASSWORD") or ""
        self._prometheus_port = settings.get("ENVOY_PROMETHEUS_PORT") or "9091"
        self._grafana_url = (
            settings.get("GRAFANA_ROOT_URL") or f"http://localhost:{self._grafana_port}/"
        )

    @property
    def grafana_configured(self) -> bool:
        return bool(self._grafana_password)

    def _run(
        self, *args: str, grafana: bool = False, overrides: dict[str, str] | None = None
    ) -> str:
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
                "ENVOY_PROMETHEUS_PORT": self._prometheus_port,
                "GRAFANA_AUTH_PROXY_ENABLED": self._grafana_auth_proxy,
                "GRAFANA_ADMIN_PASSWORD": self._grafana_password,
                "GRAFANA_PORT": self._grafana_port,
                "GRAFANA_ROOT_URL": self._grafana_url,
                "GRAFANA_COOKIE_SECURE": str(self._grafana_url.startswith("https://")).lower(),
            }
        if overrides is not None:
            env |= overrides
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
            if grafana:
                detail = self._redact_grafana_password(detail)
            raise ValueError(f"Docker Compose failed: {detail}") from None

    def _redact_grafana_password(self, text: str) -> str:
        if self._grafana_password:
            return text.replace(self._grafana_password, "***")
        return text

    def start(self) -> None:
        self._log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        loki = Path(__file__).with_name("loki.yml").read_text(encoding="utf-8")
        alloy = Path(__file__).with_name("alloy-package.alloy").read_text(encoding="utf-8")
        overrides = _compose_configs("loki", FILE=loki) | _compose_configs("alloy", FILE=alloy)
        self._run("up", "-d", "--remove-orphans", overrides=overrides)

    def _prometheus_targets(self) -> dict[str, str]:
        config = TomlConfigSettingsSource(CailaSettings, toml_file=self._settings_file).toml_data
        metrics = MetricsConfig.model_validate(
            GRAFANA_METRICS_PORTS
            | {key: config[key] for key in MetricsConfig.model_fields if key in config}
        )
        host = {"0.0.0.0": "127.0.0.1", "::": "::1", "": "127.0.0.1"}.get(
            metrics.metrics_host, metrics.metrics_host
        )
        if ":" in host:
            host = f"[{host}]"
        return {
            "ENVOY_BOT_METRICS_TARGET": f"{host}:{metrics.metrics_port}",
            "ENVOY_CAILA_METRICS_TARGET": f"{host}:{metrics.caila_metrics_port}",
        }

    def _grafana_configs(self) -> dict[str, str]:
        directory = Path(__file__).with_name("grafana")
        files = {
            "LOKI": "envoy-loki.yaml",
            "PROMETHEUS": "envoy-prometheus.yaml",
            "DASHBOARDS": "envoy-dashboards.yaml",
            "LOGS": "envoy-logs.json",
            "CAILA": "envoy-caila.json",
            "REDIS": "envoy-redis.json",
            "POSTGRES": "envoy-postgres.json",
        }
        return _compose_configs(
            "grafana",
            **{
                name: (directory / filename).read_text(encoding="utf-8")
                for name, filename in files.items()
            },
        )

    def _prometheus_configs(self) -> dict[str, str]:
        template = Path(__file__).with_name("prometheus-local.yml").read_text(encoding="utf-8")
        rules = Path(__file__).with_name("prometheus-work-rules.yml").read_text(encoding="utf-8")
        config = Template(template).substitute(self._prometheus_targets())
        return _compose_configs("prometheus", FILE=config, RULES=rules)

    def start_grafana(self, *, restarting: bool = False) -> None:
        if not self.grafana_configured:
            raise ValueError("Set GRAFANA_ADMIN_PASSWORD in .env or in the environment.")
        overrides = self._prometheus_configs() | self._grafana_configs()
        if restarting:
            self.stop(grafana=True)
        self.start()
        try:
            self._run("up", "--wait", "--wait-timeout", "90", grafana=True, overrides=overrides)
        except ValueError as exc:
            try:
                logs = self.grafana_logs().strip()
            except OSError, ValueError:
                logs = ""
            if logs:
                raise ValueError(f"{exc}\nGrafana logs:\n{logs}") from None
            raise

    def stop(self, *, volumes: bool = False, grafana: bool = False) -> None:
        self._run(*(("down", "--volumes") if volumes else ("stop",)), grafana=grafana)

    def grafana_status(self) -> str:
        status = self._run("ps", "--all", "--format", "{{.Status}}", "grafana", grafana=True)
        return status.strip() or "stopped (no container)"

    def grafana_logs(self) -> str:
        logs = self._run("logs", "--no-color", "--tail", "100", "grafana", grafana=True)
        return self._redact_grafana_password(logs)
