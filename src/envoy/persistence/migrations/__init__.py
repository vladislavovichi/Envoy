from alembic.config import Config
from sqlalchemy.engine import Connection


def migration_config(connection: Connection | None = None) -> Config:
    config = Config()
    config.set_main_option("script_location", "envoy.persistence:migrations")
    if connection is not None:
        config.attributes["connection"] = connection
    return config
