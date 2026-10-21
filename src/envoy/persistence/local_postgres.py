import os
import subprocess
from hashlib import sha256
from pathlib import Path

from sqlalchemy import URL


def start_postgres(directory: Path, password: str) -> str:
    project = f"envoy-db-{sha256(os.fsencode(directory)).hexdigest()[:16]}"
    compose = [
        "docker",
        "compose",
        "--env-file",
        os.devnull,
        "--project-name",
        project,
        "-f",
        str(Path(__file__).with_name("postgres.compose.yaml")),
    ]
    env = os.environ | {"ENVOY_LOCAL_POSTGRES_PASSWORD": password}
    try:
        subprocess.run(
            [*compose, "up", "--wait", "--wait-timeout", "120", "postgres"],
            env=env,
            capture_output=True,
            text=True,
            check=True,
            timeout=300,
        )
        binding = subprocess.run(
            [*compose, "port", "postgres", "5432"],
            env=env,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout.strip()
    except FileNotFoundError:
        raise ValueError("Install and start Docker with the Compose plugin.") from None
    except subprocess.TimeoutExpired:
        raise ValueError("Docker Compose timed out while starting PostgreSQL.") from None
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.strip().replace(password, "***")
        raise ValueError(f"Docker Compose failed to start PostgreSQL.\n{detail}") from None

    host, _, port = binding.rpartition(":")
    if host != "127.0.0.1" or not port.isdecimal():
        raise ValueError("Docker Compose did not publish PostgreSQL on 127.0.0.1.")
    return URL.create(
        "postgresql+asyncpg",
        username="envoy",
        password=password,
        host=host,
        port=int(port),
        database="envoy",
    ).render_as_string(hide_password=False)
