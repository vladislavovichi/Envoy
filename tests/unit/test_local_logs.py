import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from envoy.observability.local_logs import LocalLogs


def test_local_logs_starts_compose_with_installation_log_directory(tmp_path: Path) -> None:
    with patch("envoy.observability.local_logs.subprocess.run") as run:
        LocalLogs(tmp_path).start()

    command = run.call_args.args[0]
    assert command[-3:] == ["up", "-d", "--remove-orphans"]
    assert run.call_args.kwargs["env"]["ENVOY_LOG_DIR"] == str(tmp_path.resolve() / ".envoy")
    assert (tmp_path / ".envoy").is_dir()


def test_local_logs_reports_compose_failure(tmp_path: Path) -> None:
    error = subprocess.CalledProcessError(1, "docker", stderr="daemon unavailable")
    with patch("envoy.observability.local_logs.subprocess.run", side_effect=error):
        with pytest.raises(ValueError, match="daemon unavailable"):
            LocalLogs(tmp_path).start()


def test_grafana_passes_provisioning_contents_to_compose(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("GRAFANA_ADMIN_PASSWORD", "example-password")
    monkeypatch.setenv("GRAFANA_AUTH_PROXY_ENABLED", "true")
    with patch("envoy.observability.local_logs.subprocess.run") as run:
        LocalLogs(tmp_path).start_grafana()

    start = run.call_args_list[-1]
    command = start.args[0]
    env = start.kwargs["env"]
    assert env["GRAFANA_AUTH_PROXY_ENABLED"] == "true"
    compose_path = Path(command[7])
    compose = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    assets = compose_path.with_name("grafana")
    for config in compose["services"]["grafana"]["configs"]:
        source = config["source"]
        variable = compose["configs"][source]["environment"]
        filename = (
            "envoy-dashboards.yaml"
            if source == "grafana-dashboards"
            else Path(config["target"]).name
        )
        assert env[variable] == (assets / filename).read_text(encoding="utf-8")
    assert len(env["ENVOY_GRAFANA_CONFIG_HASH"]) == 64
