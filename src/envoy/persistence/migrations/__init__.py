from alembic.config import Config


def migration_config() -> Config:
    config = Config()
    config.set_main_option("script_location", "envoy.persistence:migrations")
    return config
