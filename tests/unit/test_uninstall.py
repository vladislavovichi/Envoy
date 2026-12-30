import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from envoy.cli import app
from envoy.local_docker import compose_project


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    root = tmp_path / "deployment"
    root.mkdir()
    monkeypatch.chdir(root)
    Path("envoy.toml").write_text('telegram_transport = "aiogram"\n')
    Path("envoy.telegram.toml").touch()
    Path(".env").write_text("ENVOY_KEY=private\n# shared\nOTHER=keep\n")
    Path(".envoy").mkdir()
    Path(".envoy/bot.log").touch()
    Path("notes").touch()
    tool = tmp_path / "tools/envoy"
    tool.mkdir(parents=True)
    (tool / "uv-receipt.toml").touch()
    monkeypatch.setattr(sys, "prefix", str(tool))
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=str(tool.parent))

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr("envoy.bot_process.stop_bot", lambda: None)
    monkeypatch.setattr("envoy.caila_cli.stop_caila", lambda: True)
    return calls


def invoke(*args, answer=None):
    return CliRunner().invoke(app, ["uninstall", *args], input=answer)


@pytest.mark.parametrize("flag", ["--all", "-all"])
def test_purge_only_deployment(deployment, flag):
    result = invoke(flag, "--yes")
    assert result.exit_code == 0, (result.output, result.exception)
    assert "private" not in result.output
    assert set(Path.cwd().iterdir()) == {Path.cwd() / name for name in (".env", "notes")}
    assert Path(".env").read_text() == "# shared\nOTHER=keep\n"
    assert deployment[-1] == ["uv", "tool", "uninstall", "envoy"]
    commands = deployment[1:-1]
    projects = {compose_project(Path.cwd(), component) for component in ("logs", "redis", "db")}
    projects.add(compose_project(Path.cwd(), "logs") + "-grafana")
    assert {cmd[cmd.index("--project-name") + 1] for cmd in commands} == projects
    assert all(cmd[-2:] == ["down", "--volumes"] for cmd in commands)


def test_default_preserves_state(deployment):
    result = invoke(answer="y\n")
    assert result.exit_code == 0, result.output
    assert all("stop" in cmd for cmd in deployment[1:-1])
    assert deployment[-1] == ["uv", "tool", "uninstall", "envoy"]
    assert Path(".envoy/bot.log").exists()
    assert Path("envoy.toml").exists()
    assert "ENVOY_KEY" in Path(".env").read_text()


def test_preview_and_decline_are_read_only(deployment):
    assert invoke("--all", "--dry-run").exit_code == 0
    assert invoke("--all", answer="n\n").exit_code != 0
    assert deployment == [["uv", "tool", "dir"]] * 2
    assert not Path(".envoy-update.lock").exists()


def test_refuse_linked_state(deployment):
    Path(".envoy/link").symlink_to(Path.cwd().parent)
    assert invoke("--all", "--yes").exit_code != 0
    assert not deployment


def test_refuse_other_python_environment(deployment, monkeypatch):
    monkeypatch.setattr(sys, "prefix", str(Path.cwd()))
    assert invoke("--yes").exit_code != 0
    assert deployment == [["uv", "tool", "dir"]]


def test_shutdown_failure_keeps_files_and_tool(deployment, monkeypatch):
    monkeypatch.setattr("envoy.caila_cli.stop_caila", lambda: False)
    assert invoke("--all", "--yes").exit_code != 0
    assert deployment == [["uv", "tool", "dir"]]
    assert Path("envoy.toml").exists()
    assert Path(".envoy/bot.log").exists()
