import os
import subprocess
import sys
from importlib.metadata import version


def test_cli_reports_installed_version_without_configuration(tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", "envoy", "--version"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )

    assert result.stdout.strip() == version("envoy")


def test_cli_finds_migrations_outside_checkout(tmp_path):
    env = {name: value for name, value in os.environ.items() if not name.startswith("ENVOY_")}
    env.update(
        ENVOY_DATABASE_URL="postgresql+asyncpg://envoy@localhost/envoy",
        ENVOY_AGENT_KEY="11" * 32,
        ENVOY_MASTER_KEY="22" * 32,
    )
    result = subprocess.run(
        [sys.executable, "-m", "envoy", "migrate", "--sql"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )

    assert "CREATE TABLE journal_entries" in result.stdout
    assert "CREATE TABLE reputation_events" in result.stdout
