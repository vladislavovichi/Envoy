import os
import sys
from pathlib import Path

from sqlalchemy import URL

if not os.environ.get("ENVOY_DATABASE_URL"):
    password = os.environ.get("ENVOY_KUBE_POSTGRES_PASSWORD")
    if password is None:
        password = Path("/run/envoy-postgres/password").read_text().rstrip("\n")
    url = URL.create(
        "postgresql+asyncpg",
        username=os.environ["POSTGRES_USER"],
        password=password,
        host="postgres",
        port=5432,
        database=os.environ["POSTGRES_DB"],
    )
    os.environ["ENVOY_DATABASE_URL"] = url.render_as_string(hide_password=False)

os.execvp(sys.argv[1], sys.argv[1:])
