import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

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
