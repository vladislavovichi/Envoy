import os
import subprocess
import sys
import tomllib
from importlib.metadata import version
from stat import S_IMODE

import pytest
import yaml
from dotenv import dotenv_values
from sqlalchemy import make_url
from typer.testing import CliRunner

from envoy.cli import app


def cli(tmp_path, *args, **environ):
    env = {name: value for name, value in os.environ.items() if not name.startswith("ENVOY_")}
    return subprocess.run(
        [sys.executable, "-m", "envoy", *args],
        cwd=tmp_path,
        env=env | environ,
        capture_output=True,
        text=True,
        timeout=30,
    )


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


def test_kube_cli_prints_packaged_template_outside_checkout(tmp_path):
    result = cli(tmp_path, "kube", "config")

    assert result.returncode == 0, result.stderr
    config = tomllib.loads(result.stdout)
    assert config["journal_store"] == "postgres"
    assert config["kubernetes_status_snapshot"] == "/run/envoy-status/containers.json"


def test_kube_cli_forwards_log_options(tmp_path):
    kubectl = tmp_path / "kubectl"
    kubectl.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\nexit 7\n")
    kubectl.chmod(0o700)

    result = cli(
        tmp_path,
        "kube",
        "logs",
        "caila",
        "--previous",
        "--tail",
        "10",
        ENVOY_KUBE_CONTEXT="test-context",
        ENVOY_KUBE_NAMESPACE="test-namespace",
        PATH=f"{tmp_path}:{os.environ['PATH']}",
    )

    assert result.returncode == 7
    assert result.stdout.splitlines() == [
        "--context",
        "test-context",
        "--namespace",
        "test-namespace",
        "logs",
        "pod/envoy-0",
        "-c",
        "caila",
        "--previous",
        "--tail",
        "10",
    ]


def test_cli_finds_migrations_outside_checkout(tmp_path):
    (tmp_path / ".env").write_text(
        "ENVOY_DATABASE_URL=postgresql://envoy@localhost/envoy\n"
        "ENVOY_AGENT_KEY=placeholder\n"
        "ENVOY_MASTER_KEY=placeholder\n"
    )
    (tmp_path / "envoy.toml").write_text('telegram_transport = "aiogram"\n')
    result = cli(tmp_path, "migrate", "--sql")

    assert result.returncode == 0, result.stderr
    assert "CREATE TABLE journal_entries" in result.stdout
    assert "CREATE TABLE reputation_events" in result.stdout


def test_init_sets_up_deployment_and_preserves_existing_values(tmp_path):
    config = tmp_path / "envoy.toml"
    config.write_text('# Local settings\nminiapp_port = 8081\ncaila_model = "custom-model"\n')
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"ENVOY_AGENT_KEY={'a1' * 32}\n"
        "ENVOY_DATABASE_URL=postgresql://envoy@localhost/envoy\n"
        "ENVOY_BOT_TOKEN=123456:example-token\n"
        "ENVOY_CAILA_API_KEY=example-api-key\n"
    )
    env_file.chmod(0o644)

    result = cli(
        tmp_path, "init", "bot", "--owner-id", "123", "--miniapp-url", "https://example.org/app/"
    )

    assert result.returncode == 0, result.stderr
    settings = tomllib.loads(config.read_text())
    assert settings["journal_store"] == "postgres"
    assert settings["telegram_transport"] == "aiogram"
    assert settings["owner_ids"] == [123]
    assert settings["miniapp_port"] == 8081
    assert settings["owner_view"] == "widget"
    assert settings["miniapp_url"] == "https://example.org/app/"
    assert settings["caila_endpoint"] == "https://caila.io/api/openai/v1/chat/completions"
    assert settings["caila_model"] == "custom-model"
    assert "# Local settings" in config.read_text()
    secrets = dotenv_values(env_file)
    assert secrets["ENVOY_AGENT_KEY"] == "a1" * 32
    assert len(bytes.fromhex(secrets["ENVOY_MASTER_KEY"])) == 32
    assert secrets["ENVOY_CAILA_API_KEY"] == "example-api-key"
    assert S_IMODE(env_file.stat().st_mode) == 0o600

    previous = config.read_bytes(), env_file.read_bytes()
    assert cli(tmp_path, "init", "bot").returncode == 0
    assert (config.read_bytes(), env_file.read_bytes()) == previous


def test_init_prompts_for_missing_values_after_unattended_setup(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    result = cli(tmp_path, "init", "bot", "--no-input")
    assert result.returncode == 0, result.stderr
    initial = dotenv_values(env_file)
    assert not initial["ENVOY_BOT_TOKEN"]

    monkeypatch.chdir(tmp_path)
    for name in os.environ.keys() & initial.keys():
        monkeypatch.delenv(name)
    result = CliRunner().invoke(
        app,
        ["init", "bot"],
        input="0\n123\nexample-api-key\n123456:example-token\n",
    )

    assert result.exit_code == 0, result.output
    assert "example-api-key" not in result.output
    assert tomllib.loads((tmp_path / "envoy.toml").read_text())["owner_ids"] == [123]
    saved = dotenv_values(env_file)
    assert saved["ENVOY_AGENT_KEY"] == initial["ENVOY_AGENT_KEY"]
    assert saved["ENVOY_BOT_TOKEN"] == "123456:example-token"


def test_init_only_replaces_invalid_keys_when_requested(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(f"ENVOY_AGENT_KEY=placeholder\nENVOY_MASTER_KEY={'ab' * 32}\n")
    assert cli(tmp_path, "init", "bot", "--no-input").returncode == 0
    assert dotenv_values(env_file)["ENVOY_AGENT_KEY"] == "placeholder"

    result = cli(tmp_path, "init", "bot", "--no-input", "--replace-invalid-keys")
    assert result.returncode == 0, result.stderr
    saved = dotenv_values(env_file)
    assert len(bytes.fromhex(saved["ENVOY_AGENT_KEY"])) == 32
    assert saved["ENVOY_MASTER_KEY"] == "ab" * 32


def test_init_bot_configures_bot_without_database_url(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in os.environ:
        if name.startswith("ENVOY_"):
            monkeypatch.delenv(name)

    result = CliRunner().invoke(
        app, ["init", "bot", "--owner-id", "123"], input="example-api-key\n123456:example-token\n"
    )

    assert result.exit_code == 0, result.output
    saved = dotenv_values(tmp_path / ".env")
    assert saved["ENVOY_BOT_TOKEN"] == "123456:example-token"
    assert "ENVOY_DATABASE_URL" not in saved
    assert tomllib.loads((tmp_path / "envoy.toml").read_text())["owner_ids"] == [123]


def test_init_db_persists_local_credentials_and_keeps_them_on_retry(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ENVOY_DATABASE_URL", raising=False)
    docker_passwords = []
    migrated_urls = []

    def docker(command, *, env, **kwargs):
        if "up" in command:
            docker_passwords.append(env["ENVOY_LOCAL_POSTGRES_PASSWORD"])
            return subprocess.CompletedProcess(command, 0, stdout="")
        assert command[-3:] == ["port", "postgres", "5432"]
        return subprocess.CompletedProcess(command, 0, stdout="127.0.0.1:49153\n")

    async def migrate(url):
        migrated_urls.append(url)

    monkeypatch.setattr(subprocess, "run", docker)
    monkeypatch.setattr("envoy.persistence.provision.prepare_database", migrate)
    env_file = tmp_path / ".env"
    env_file.write_text("ENVOY_BOT_TOKEN=123456:example-token\n")

    result = CliRunner().invoke(app, ["init", "db"])

    assert result.exit_code == 0, result.output
    saved = dotenv_values(env_file)
    url = make_url(saved["ENVOY_DATABASE_URL"])
    assert (url.host, url.port, url.database) == ("127.0.0.1", 49153, "envoy")
    assert url.password == docker_passwords[0]
    assert len(bytes.fromhex(url.password)) == 32
    assert url.password not in result.output
    assert saved["ENVOY_BOT_TOKEN"] == "123456:example-token"
    assert S_IMODE(env_file.stat().st_mode) == 0o600

    result = CliRunner().invoke(app, ["init", "db"])

    assert result.exit_code == 0, result.output
    assert docker_passwords == [url.password, url.password]
    assert migrated_urls == [saved["ENVOY_DATABASE_URL"]] * 2
    assert dotenv_values(env_file) == saved


def test_cli_manages_background_bot_and_local_db(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ENVOY_DATABASE_URL", raising=False)
    (tmp_path / "envoy.toml").write_text('journal_store = "postgres"\n')
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"ENVOY_AGENT_KEY={'a1' * 32}\n"
        f"ENVOY_MASTER_KEY={'b1' * 32}\n"
        "ENVOY_CAILA_API_KEY=example-api-key\n"
        "ENVOY_LOCAL_POSTGRES_PASSWORD=local-password\n"
        "ENVOY_DATABASE_URL=postgresql://envoy:local-password@127.0.0.1:49153/envoy\n"
    )
    commands = []
    log_commands = []

    def docker(command, *, env, **kwargs):
        if command[7].endswith("/grafana.compose.yaml"):
            assert command[8:] == ["stop"]
            return subprocess.CompletedProcess(command, 0, stdout="")
        if command[7].endswith("/logging.compose.yaml"):
            assert env["ENVOY_LOG_DIR"] == str(tmp_path.resolve() / ".envoy")
            log_commands.append(command[8:])
            return subprocess.CompletedProcess(command, 0, stdout="")
        action = command[8]
        commands.append(action)
        if action == "stop":
            assert command[9:] == ["postgres"]
            assert children[-1].wait(timeout=5) == -15
        output = {
            "up": "",
            "port": "127.0.0.1:49154\n",
            "ps": "Up (healthy)\n",
            "logs": "postgres | ready to accept connections\n",
            "stop": "",
        }
        return subprocess.CompletedProcess(command, 0, stdout=output[action])

    popen = subprocess.Popen
    children = []

    def migrate():
        assert make_url(dotenv_values(env_file)["ENVOY_DATABASE_URL"]).port == 49154
        commands.append("migrate")

    def run_bot(command, **kwargs):
        if command[-3:] == ["up", "caila", "--foreground"]:
            return popen(command, **kwargs)
        assert command == [sys.executable, "-u", "-m", "envoy", "up", "bot", "--foreground"]
        assert kwargs["start_new_session"] is True
        assert kwargs["stdin"] == subprocess.DEVNULL
        os.write(kwargs["stdout"].fileno(), b"bot started\n")
        child = popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            **kwargs,
        )
        children.append(child)
        return child

    monkeypatch.setattr(subprocess, "run", docker)
    monkeypatch.setattr(subprocess, "Popen", run_bot)
    monkeypatch.setattr("envoy.cli.migrate", migrate)
    runner = CliRunner()
    try:
        result = runner.invoke(app, ["up", "all", "--migrate"])
        assert result.exit_code == 0, result.output
        result = runner.invoke(app, ["up", "all", "--migrate"])
        assert result.exit_code == 0, result.output
        assert len(children) == 1

        result = runner.invoke(app, ["status"])
        assert result.exit_code == 0, result.output
        assert f"Bot: running (PID {children[0].pid})" in result.output
        assert "Up (healthy)" in result.output

        result = runner.invoke(app, ["logs", "db"])
        assert result.exit_code == 0, result.output
        assert "ready to accept connections" in result.output

        result = runner.invoke(app, ["restart", "bot", "--migrate"])
        assert result.exit_code == 0, result.output
        assert len(children) == 2
        assert children[0].wait(timeout=5) == -15
        assert children[1].poll() is None

        result = runner.invoke(app, ["stop", "all"])
        assert result.exit_code == 0, result.output
        assert children[1].wait(timeout=5) == -15
    finally:
        for child in children:
            child.terminate()
            child.wait(timeout=5)
        runner.invoke(app, ["stop", "caila"])

    assert commands == [
        "up",
        "port",
        "migrate",
        "up",
        "port",
        "migrate",
        "ps",
        "logs",
        "up",
        "port",
        "migrate",
        "stop",
    ]
    assert log_commands == [["up", "-d", "--remove-orphans"]] * 3 + [["stop"]]
    result = runner.invoke(app, ["status"])
    assert result.exit_code == 0, result.output
    assert "Bot: stopped" in result.output
    result = runner.invoke(app, ["logs", "bot"])
    assert result.exit_code == 0, result.output
    assert "bot started" in result.output


def test_status_with_external_database_does_not_use_docker(tmp_path):
    (tmp_path / ".env").write_text("ENVOY_LOCAL_POSTGRES_PASSWORD=local-password\n")
    result = cli(tmp_path, "status", ENVOY_DATABASE_URL="postgresql://envoy@db.example/envoy")

    assert result.returncode == 0, result.stderr
    assert "Bot: stopped" in result.stdout
    assert "DB: external PostgreSQL" in result.stdout


def test_stop_ignores_stale_pid_and_external_database(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ENVOY_DATABASE_URL", "postgresql://envoy@db.example/envoy")
    (tmp_path / ".env").write_text("ENVOY_LOCAL_POSTGRES_PASSWORD=local-password\n")
    state = tmp_path / ".envoy"
    state.mkdir()

    def docker(command, **kwargs):
        assert command[7].endswith(("/logging.compose.yaml", "/grafana.compose.yaml"))
        assert command[8:] == ["stop"]
        return subprocess.CompletedProcess(command, 0, stdout="")

    monkeypatch.setattr(subprocess, "run", docker)
    with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) as unrelated:
        try:
            (state / "bot.pid").write_text(f"{unrelated.pid}\n")
            for _ in range(2):
                result = CliRunner().invoke(app, ["stop"])
                assert result.exit_code == 0, result.output
                assert unrelated.poll() is None
        finally:
            unrelated.terminate()


def test_status_checks_telegram_menu_url(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ENVOY_AGENT_KEY", "a1" * 32)
    monkeypatch.setenv("ENVOY_MASTER_KEY", "b1" * 32)
    monkeypatch.setenv("ENVOY_BOT_TOKEN", "123456:example-token")
    (tmp_path / "envoy.toml").write_text('miniapp_url = "https://example.org/app/"\n')

    async def get_menu(adapter, method):
        assert method == "getChatMenuButton"
        return {"type": "web_app", "web_app": {"url": "https://old.example.org/app/"}}

    monkeypatch.setattr("envoy.telegram.adapter.AiogramAdapter.call_raw", get_menu)

    result = CliRunner().invoke(app, ["status", "miniapp", "url", "--telegram"])

    assert result.exit_code == 0, result.output
    assert "Telegram menu URL: https://old.example.org/app/" in result.output
    assert "Telegram menu URL differs from the bot link." in result.output


def test_database_commands_use_the_local_database_only(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ENVOY_DATABASE_URL", raising=False)
    (tmp_path / ".env").write_text("ENVOY_LOCAL_POSTGRES_PASSWORD=local-password\n")
    actions = []

    def docker(command, **kwargs):
        action = command[8]
        actions.append(action)
        output = {"port": "127.0.0.1:49153\n", "ps": "Up (healthy)\n"}
        return subprocess.CompletedProcess(command, 0, stdout=output.get(action, ""))

    monkeypatch.setattr(subprocess, "run", docker)
    runner = CliRunner()
    for action in ("up", "status", "restart", "stop"):
        result = runner.invoke(app, [action, "db"])
        assert result.exit_code == 0, result.output
        assert "Bot:" not in result.output

    assert actions == ["up", "port", "ps", "stop", "up", "port", "stop"]


def test_stop_stops_local_database_when_caila_is_supervised(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ENVOY_DATABASE_URL", raising=False)
    monkeypatch.setattr("envoy.caila_service.caila_ready", lambda: True)
    (tmp_path / ".env").write_text("ENVOY_LOCAL_POSTGRES_PASSWORD=local-password\n")
    stopped = []

    def docker(command, **kwargs):
        stopped.append(command[8:])
        return subprocess.CompletedProcess(command, 0, stdout="")

    monkeypatch.setattr(subprocess, "run", docker)
    result = CliRunner().invoke(app, ["stop"])

    assert result.exit_code == 0, result.output
    assert "Caila is managed externally." in result.output
    assert stopped == [["stop", "postgres"], ["stop"], ["stop"]]


def test_stop_removes_only_selected_docker_volumes(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ENVOY_DATABASE_URL", raising=False)
    (tmp_path / ".env").write_text("ENVOY_LOCAL_POSTGRES_PASSWORD=local-password\n")
    commands = []

    def docker(command, **kwargs):
        assert command[8:] == ["down", "--volumes"]
        commands.append(command[5])
        return subprocess.CompletedProcess(command, 0, stdout="")

    monkeypatch.setattr(subprocess, "run", docker)
    runner = CliRunner()
    result = runner.invoke(app, ["stop", "miniapp", "-v"])
    assert result.exit_code == 2, result.output
    assert commands == []

    result = runner.invoke(app, ["stop", "db", "-v"])
    assert result.exit_code == 0, result.output
    (database,) = commands
    assert database.startswith("envoy-db-")

    commands.clear()
    result = runner.invoke(app, ["stop", "all", "--volumes"])
    assert result.exit_code == 0, result.output
    assert commands[0] == database
    assert commands[1] == f"{commands[2]}-grafana"


def test_grafana_lifecycle_uses_installation_logs_and_metrics(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GRAFANA_ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("GRAFANA_ROOT_URL", raising=False)
    monkeypatch.delenv("GRAFANA_PORT", raising=False)
    monkeypatch.delenv("ENVOY_LOKI_PORT", raising=False)
    monkeypatch.delenv("ENVOY_PROMETHEUS_PORT", raising=False)
    commands = []

    def docker(command, *, env, **kwargs):
        project = command[5]
        action = command[8:]
        if project.endswith("-grafana"):
            assert env["ENVOY_LOKI_PORT"] == "13100"
            assert env["ENVOY_PROMETHEUS_PORT"] == "19091"
            if action[0] == "up":
                jobs = yaml.safe_load(env["ENVOY_PROMETHEUS_CONFIG_FILE"])["scrape_configs"]
                assert [job["static_configs"] for job in jobs] == [
                    [{"targets": ["[::1]:19108"]}],
                    [{"targets": ["[::1]:9109"]}],
                ]
            assert env["GRAFANA_ADMIN_PASSWORD"] == "example-grafana-password"
            assert env["GRAFANA_ROOT_URL"] == "http://localhost:8081/"
            assert env["GRAFANA_COOKIE_SECURE"] == "false"
        commands.append((project, action))
        output = {"ps": "Up (healthy)", "logs": "Grafana ready\n"}.get(action[0], "")
        return subprocess.CompletedProcess(command, 0, stdout=output)

    monkeypatch.setattr(subprocess, "run", docker)
    runner = CliRunner()
    result = runner.invoke(app, ["up", "grafana"])
    assert result.exit_code == 1
    assert "GRAFANA_ADMIN_PASSWORD" in result.output
    assert commands == []

    (tmp_path / ".env").write_text(
        "GRAFANA_ADMIN_PASSWORD=example-grafana-password\n"
        "ENVOY_LOKI_PORT=13100\nENVOY_PROMETHEUS_PORT=19091\n"
    )
    (tmp_path / "envoy.toml").write_text('metrics_host = "::"\nmetrics_port = 19108\n')
    for args, expected in (
        (["up", "grafana"], "Grafana is running."),
        (["status", "grafana"], "Grafana: Up (healthy)"),
        (["logs", "grafana"], "Grafana ready"),
        (["restart", "grafana"], "Grafana is running."),
        (["stop", "grafana", "-v"], "Grafana is stopped."),
    ):
        result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output
        assert expected in result.output
        assert "example-grafana-password" not in result.output

    loki = commands[0][0]
    grafana = f"{loki}-grafana"
    assert commands == [
        (loki, ["up", "-d", "--remove-orphans"]),
        (grafana, ["up", "--wait", "--wait-timeout", "90"]),
        (grafana, ["ps", "--all", "--format", "{{.Status}}", "grafana"]),
        (grafana, ["logs", "--no-color", "--tail", "100", "grafana"]),
        (grafana, ["stop"]),
        (loki, ["up", "-d", "--remove-orphans"]),
        (grafana, ["up", "--wait", "--wait-timeout", "90"]),
        (grafana, ["down", "--volumes"]),
    ]


@pytest.mark.parametrize("logs_available", [True, False])
def test_grafana_restart_reports_startup_failure(tmp_path, monkeypatch, logs_available):
    monkeypatch.chdir(tmp_path)
    password = "example-grafana-password"
    monkeypatch.setenv("GRAFANA_ADMIN_PASSWORD", password)

    def docker(command, **kwargs):
        action = command[8:]
        if action[:2] == ["up", "--wait"]:
            raise subprocess.CalledProcessError(1, command, stderr="container grafana is unhealthy")
        if action[0] == "logs":
            assert action == ["logs", "--no-color", "--tail", "100", "grafana"]
            if not logs_available:
                raise subprocess.CalledProcessError(1, command, stderr="no container")
            return subprocess.CompletedProcess(command, 0, stdout=f"startup error {password}\n")
        return subprocess.CompletedProcess(command, 0, stdout="")

    monkeypatch.setattr(subprocess, "run", docker)
    result = CliRunner().invoke(app, ["restart", "grafana"])

    assert result.exit_code == 1, result.output
    assert "container grafana is unhealthy" in result.output
    assert ("Grafana logs:\nstartup error ***" in result.output) == logs_available
    assert password not in result.output


def test_cli_manages_local_redis(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ENVOY_REDIS_URL", raising=False)
    commands = []
    passwords = []

    def docker(command, *, env, **kwargs):
        assert command[7].endswith("/redis.compose.yaml")
        commands.append(command[8])
        passwords.append(env["ENVOY_LOCAL_REDIS_PASSWORD"])
        output = {"port": "127.0.0.1:49155\n", "ps": "Up (healthy)\n", "logs": "Redis ready\n"}
        return subprocess.CompletedProcess(command, 0, stdout=output.get(command[8], ""))

    monkeypatch.setattr(subprocess, "run", docker)
    runner = CliRunner()
    for args in (
        ["init", "redis"],
        ["restart", "redis"],
        ["status", "redis"],
        ["logs", "redis"],
        ["stop", "redis"],
    ):
        result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output
        assert passwords[0] not in result.output
    assert commands == ["up", "port", "stop", "up", "port", "ps", "logs", "stop"]
    assert passwords == [passwords[0]] * len(commands)
    env_file = tmp_path / ".env"
    assert (
        dotenv_values(env_file)["ENVOY_REDIS_URL"] == f"redis://:{passwords[0]}@127.0.0.1:49155/0"
    )
    assert S_IMODE(env_file.stat().st_mode) == 0o600
