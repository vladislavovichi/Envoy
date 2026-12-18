import importlib.util
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, call

import pytest


@pytest.mark.parametrize(
    ("state", "health", "uptime", "recent_attempt", "restart"),
    [
        ("running", "unhealthy", 360, False, True),
        ("running", "unhealthy", 240, False, False),
        ("running", "unhealthy", 360, True, False),
        ("running", "healthy", 360, False, False),
        ("exited", "unhealthy", 360, False, False),
    ],
)
def test_autoheal_rechecks_state_and_limits_restarts(
    monkeypatch, state, health, uptime, recent_attempt, restart
) -> None:
    spec = importlib.util.spec_from_file_location("collect_status", "docker/collect_status.py")
    assert spec is not None
    assert spec.loader is not None
    collector = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(collector)
    now = datetime.now(UTC)
    request = Mock(
        return_value={
            "State": {
                "Status": state,
                "Health": {"Status": health},
                "StartedAt": (now - timedelta(seconds=uptime)).isoformat(),
            }
        }
    )
    monkeypatch.setattr(collector, "docker_request", request)
    attempted = {"app": now} if recent_attempt else {}

    collector.heal([("app", "test-container")], attempted)

    expected = [] if recent_attempt else [call("GET", "/containers/test-container/json")]
    if restart:
        expected.append(call("POST", "/containers/test-container/restart", timeout=100))
        assert attempted["app"] >= now
    assert request.call_args_list == expected
