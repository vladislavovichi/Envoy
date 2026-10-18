import subprocess
import sys

from dotenv import dotenv_values

from envoy.app.settings import Settings


def test_test_environment_is_valid_and_does_not_overwrite_secrets(tmp_path) -> None:
    destination = tmp_path / ".env"
    command = [sys.executable, "scripts/create_test_env.py", str(destination)]
    subprocess.run(command, check=True)
    values = dotenv_values(destination)
    settings = Settings(_env_file=destination)
    assert len(bytes.fromhex(settings.master_key.get_secret_value())) == 32
    assert set(values) == {
        "ENVOY_AGENT_KEY",
        "ENVOY_MASTER_KEY",
        "ENVOY_POSTGRES_PASSWORD",
        "ENVOY_DATABASE_URL",
    }
    assert settings.database_url is not None
    assert settings.database_url.get_secret_value() == (
        f"postgresql+asyncpg://envoy:{values['ENVOY_POSTGRES_PASSWORD']}@postgres:5432/envoy_phase0"
    )
    previous = destination.read_bytes()
    assert subprocess.run(command, capture_output=True, check=False).returncode != 0
    assert destination.read_bytes() == previous
