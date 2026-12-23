import subprocess
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from envoy.app.settings import CailaSettings, Settings


def test_missing_mandatory_secrets_fail_clearly(monkeypatch) -> None:
    monkeypatch.delenv("ENVOY_AGENT_KEY", raising=False)
    monkeypatch.delenv("ENVOY_MASTER_KEY", raising=False)
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None)
    assert {item["loc"][0] for item in error.value.errors()} >= {"agent_key", "master_key"}


def test_settings_snapshot(snapshot) -> None:
    assert sorted(Settings.model_fields) == snapshot


@pytest.mark.parametrize("settings_cls", [Settings, CailaSettings])
def test_grafana_enables_metrics_defaults(tmp_path, monkeypatch, settings_cls) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GRAFANA_ADMIN_PASSWORD", raising=False)
    monkeypatch.setenv("ENVOY_AGENT_KEY", "11" * 32)
    monkeypatch.setenv("ENVOY_MASTER_KEY", "22" * 32)

    assert settings_cls().metrics_port is None
    assert settings_cls().caila_metrics_port is None

    (tmp_path / ".env").write_text("GRAFANA_ADMIN_PASSWORD=example-grafana-password\n")
    assert settings_cls().metrics_port == 9108
    assert settings_cls().caila_metrics_port == 9109

    (tmp_path / "envoy.toml").write_text("metrics_port = 19108\ncaila_metrics_port = 19109\n")
    assert settings_cls().metrics_port == 19108
    assert settings_cls().caila_metrics_port == 19109


def test_grafana_auth_proxy_uses_environment(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GRAFANA_AUTH_PROXY_ENABLED", raising=False)
    monkeypatch.setenv("ENVOY_AGENT_KEY", "11" * 32)
    monkeypatch.setenv("ENVOY_MASTER_KEY", "22" * 32)

    assert not Settings().grafana_auth_proxy

    (tmp_path / ".env").write_text("GRAFANA_AUTH_PROXY_ENABLED=true\n")
    with pytest.raises(ValidationError, match="GRAFANA_AUTH_PROXY_ENABLED requires grafana_url"):
        Settings()
    config = tmp_path / "envoy.toml"
    dashboard = 'grafana_url = "https://grafana.example.org/d/envoy"\n'
    config.write_text(dashboard)
    assert Settings().grafana_auth_proxy

    monkeypatch.setenv("GRAFANA_AUTH_PROXY_ENABLED", "false")
    assert not Settings().grafana_auth_proxy

    config.write_text(dashboard + "grafana_auth_proxy = true\n")
    with pytest.raises(ValueError, match=r"grafana_auth_proxy.*envoy\.toml"):
        Settings()


def test_env_file_is_gitignored(tmp_path) -> None:
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_bytes(Path(".gitignore").read_bytes())
    result = subprocess.run(
        ["git", "check-ignore", ".env"], cwd=tmp_path, capture_output=True, check=False
    )
    assert result.returncode == 0


def test_env_example_lists_only_secrets() -> None:
    entries = dict(
        line.split("=", 1) for line in Path(".env.example").read_text().splitlines() if "=" in line
    )
    assert entries == {
        "ENVOY_" + name.upper(): ""
        for name, field in Settings.model_fields.items()
        if field.annotation in (SecretStr, SecretStr | None)
    }


def test_toml_options_and_environment_secrets(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ENVOY_OWNER_IDS", "101")
    monkeypatch.setenv("ENVOY_AGENT_NAME", "Process")
    monkeypatch.setenv("ENVOY_AGENT_KEY", "33" * 32)
    monkeypatch.delenv("ENVOY_MASTER_KEY", raising=False)
    (tmp_path / "envoy.toml").write_text(
        'owner_ids = [42, 84]\nagent_name = "File"\nsummary_hour = 17\n'
        'caila_endpoint = "https://llm.example.com/chat/completions"\n'
        'caila_model = "test-model"\n'
        'caila_models = { "another-model" = { provider = "openai" } }\n',
        encoding="utf-8",
    )
    (tmp_path / ".env").write_text(
        f"ENVOY_AGENT_KEY={'11' * 32}\n"
        f"ENVOY_MASTER_KEY={'22' * 32}\n"
        "ENVOY_AGENT_NAME=Dotenv\nENVOY_SUMMARY_HOUR=19\n",
        encoding="utf-8",
    )
    settings = Settings()

    assert settings.owner_ids == {42, 84}
    assert settings.agent_name == "File"
    assert settings.summary_hour == 17
    assert settings.caila_endpoint == "https://llm.example.com/chat/completions"
    assert settings.caila_model == "test-model"
    assert set(settings.caila_models) == {"another-model"}
    assert settings.caila_models["another-model"].provider == "openai"
    assert settings.agent_key.get_secret_value() == "33" * 32
    assert settings.master_key.get_secret_value() == "22" * 32


def test_toml_rejects_secrets(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "envoy.toml").write_text(f'agent_key = "{"11" * 32}"\n', encoding="utf-8")

    with pytest.raises(ValueError, match=r"agent_key.*envoy\.toml"):
        Settings(_env_file=None)


def test_owner_widgets_enabled_by_default_and_text_mode_remains_configurable(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ENVOY_AGENT_KEY", "11" * 32)
    monkeypatch.setenv("ENVOY_MASTER_KEY", "22" * 32)

    assert Settings(_env_file=None).owner_view == "widget"
    (tmp_path / "envoy.toml").write_text('owner_view = "text"\n')
    assert Settings(_env_file=None).owner_view == "text"
