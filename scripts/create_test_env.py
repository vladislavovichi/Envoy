import os
import secrets
import sys
from pathlib import Path

destination = Path(sys.argv[1] if len(sys.argv) > 1 else ".env")
password = secrets.token_hex(32)
database_url = f"postgresql+asyncpg://envoy:{password}@postgres:5432/envoy_phase0"
values = {
    "ENVOY_DATABASE_URL": database_url,
    "ENVOY_AGENT_KEY": secrets.token_hex(32),
    "ENVOY_MASTER_KEY": secrets.token_hex(32),
    "ENVOY_POSTGRES_PASSWORD": password,
}
descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(descriptor, "w", encoding="utf-8") as output:
    output.write("".join(f"{key}={value}\n" for key, value in values.items()))
