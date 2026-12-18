import os
from pathlib import Path
from sys import argv

from sqlalchemy import make_url

from envoy.app.settings import DatabaseSettings

database_url = DatabaseSettings().database_url
if database_url is None:
    raise SystemExit("Set the source PostgreSQL URL in .env before migrating.")

url = make_url(database_url.get_secret_value())
if url.get_backend_name() != "postgresql" or not url.host or not url.database:
    raise SystemExit("The source must be a PostgreSQL database with a host and database name.")
if url.query.keys() - {"sslmode", "sslrootcert", "sslcert", "sslkey"}:
    raise SystemExit("The source PostgreSQL URL contains unsupported connection options.")

env = os.environ | dict(
    PGHOST=url.host,
    PGPORT=str(url.port or 5432),
    PGDATABASE=url.database,
    PGUSER=url.username or "",
    PGPASSWORD=url.password or "",
    PGCONNECT_TIMEOUT="10",
)
env.update({"PG" + key.upper(): str(value) for key, value in url.query.items()})
command = ["pg_dump", "--no-password", "--format=custom", "--file", str(Path(argv[1])), *argv[2:]]
os.execvpe(command[0], command, env)
