import subprocess
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from envoy.app.settings import Settings


def test_missing_mandatory_secrets_fail_clearly(monkeypatch) -> None:
    monkeypatch.delenv("ENVOY_AGENT_KEY", raising=False)
    monkeypatch.delenv("ENVOY_MASTER_KEY", raising=False)
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None)
    assert {item["loc"][0] for item in error.value.errors()} >= {"agent_key", "master_key"}


def test_settings_snapshot(snapshot) -> None:
    assert sorted(Settings.model_fields) == snapshot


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
        "llm_daily_token_budget = 1\n"
        'caila_model = "test-model"\n',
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
    assert "llm_daily_token_budget" not in settings.model_dump()
    assert settings.agent_key.get_secret_value() == "33" * 32
    assert settings.master_key.get_secret_value() == "22" * 32


def test_toml_rejects_secrets(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "envoy.toml").write_text(f'agent_key = "{"11" * 32}"\n', encoding="utf-8")

    with pytest.raises(ValueError, match=r"agent_key.*envoy\.toml"):
        Settings(_env_file=None)
