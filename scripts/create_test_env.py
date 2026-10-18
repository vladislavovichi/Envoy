import os
import secrets
import sys
from pathlib import Path

destination = Path(sys.argv[1] if len(sys.argv) > 1 else ".env")
values = {
    "ENVOY_AGENT_KEY": secrets.token_hex(32),
    "ENVOY_MASTER_KEY": secrets.token_hex(32),
}
descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(descriptor, "w", encoding="utf-8") as output:
    output.write("".join(f"{key}={value}\n" for key, value in values.items()))
