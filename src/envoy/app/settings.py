from math import isfinite
from pathlib import Path
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, HttpUrl, SecretStr, field_validator, model_validator
from pydantic_settings import (
    BaseSettings,
    EnvSettingsSource,
    InitSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

DEFAULT_CAILA_ENDPOINT = "https://caila.io/api/openai/v1/chat/completions"
DEFAULT_CAILA_MODEL = "claude-haiku-5-5"
GRAFANA_METRICS_PORTS = {"metrics_port": 9108, "caila_metrics_port": 9109}


class EnvoySettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="ENVOY_",
        env_ignore_empty=True,
        extra="ignore",
        hide_input_in_errors=True,
    )


class DatabaseSettings(EnvoySettings):
    database_url: SecretStr | None = None

    @field_validator("database_url")
    @classmethod
    def async_postgres_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            driver, separator, address = value.get_secret_value().partition("://")
            if separator and driver in {"postgres", "postgresql"}:
                return SecretStr(f"postgresql+asyncpg://{address}")
        return value


class RedisSettings(EnvoySettings):
    redis_url: SecretStr | None = None

    @field_validator("redis_url")
    @classmethod
    def valid_redis_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            url = urlsplit(value.get_secret_value())
            if not (
                (url.scheme in {"redis", "rediss"} and url.hostname)
                or (url.scheme == "unix" and url.path)
            ):
                raise ValueError("Use a redis://, rediss:// or unix:// Redis URL")
        return value


class MiniAppConfig(BaseModel):
    miniapp_host: str = "127.0.0.1"
    miniapp_port: int | None = Field(default=None, ge=1, le=65535)
    miniapp_url: str | None = None


class CailaModelConfig(BaseModel):
    model_config = {"extra": "forbid"}
    provider: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]+$")


class CailaConfig(BaseModel):
    caila_api_key: SecretStr | None = None
    caila_endpoint: str = Field(default=DEFAULT_CAILA_ENDPOINT, min_length=1)
    caila_model: str = Field(default=DEFAULT_CAILA_MODEL, min_length=1)
    caila_models: dict[Annotated[str, Field(min_length=1)], CailaModelConfig] = Field(
        default_factory=lambda: {
            "claude-haiku-5-5": CailaModelConfig(provider="anthropic"),
            "gpt-6.1-terra": CailaModelConfig(provider="openai"),
            "deepseek-flash": CailaModelConfig(provider="deepseek"),
            "qwen/qwen4-35b-a3b": CailaModelConfig(provider="openrouter"),
        }
    )


class MetricsConfig(BaseModel):
    metrics_host: str = "127.0.0.1"
    metrics_port: int | None = Field(default=None, ge=1, le=65535)
    caila_metrics_port: int | None = Field(default=None, ge=1, le=65535)


def grafana_metrics_defaults(*sources: PydanticBaseSettingsSource) -> dict[str, int]:
    for source in sources:
        if isinstance(source, EnvSettingsSource) and "grafana_admin_password" in source.env_vars:
            return GRAFANA_METRICS_PORTS if source.env_vars["grafana_admin_password"] else {}
    return {}


class CailaSettings(EnvoySettings, CailaConfig, MetricsConfig):
    model_config = SettingsConfigDict(toml_file="envoy.toml")

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        config = TomlConfigSettingsSource(settings_cls)
        if "caila_api_key" in config.toml_data:
            raise ValueError(
                "Set caila_api_key through the environment or .env instead of envoy.toml"
            )
        secrets = configured_secrets(CailaConfig, dotenv_settings, env_settings)
        defaults = grafana_metrics_defaults(env_settings, dotenv_settings)
        return (
            init_settings,
            InitSettingsSource(settings_cls, secrets),
            config,
            InitSettingsSource(settings_cls, defaults),
        )


class Settings(DatabaseSettings, RedisSettings, MiniAppConfig, CailaConfig, MetricsConfig):
    model_config = SettingsConfigDict(toml_file="envoy.toml", extra="forbid")
    journal_store: str = "memory"
    telegram_transport: str = "fake"
    bot_token: SecretStr | None = None
    agent_key: SecretStr
    master_key: SecretStr
    global_rate: float = Field(default=30, gt=0)
    per_chat_rate: float = Field(default=1, gt=0)
    max_retry_after: float = Field(default=60, gt=0)
    telegram_api_base: str = "https://api.telegram.org"
    owner_ids: frozenset[int] = frozenset()
    default_timezone: str = "Europe/Moscow"
    agent_name: str = "Envoy"
    inbound_max_text_length: int = Field(default=2000, gt=0)
    inbound_rate_per_minute: int = Field(default=20, gt=0)
    owner_view: Literal["text", "widget"] = "text"
    widget_topic_links: Literal["direct", "request"] = "request"
    grafana_url: HttpUrl | None = None
    grafana_auth_proxy: bool = False
    summary_enabled: bool = True
    summary_hour: int = Field(default=20, ge=0, le=23)
    payment_provider: Literal["disabled", "fake", "stars"] = "disabled"
    arbiter_user_id: int | None = Field(default=None, gt=0)
    arbiter_timeout_days: int = Field(default=7, ge=1, le=60)
    reputation_half_life_days: int = Field(default=90, ge=1, le=3650)
    agent_protocol: bool = False
    agent_bot_id: int | None = Field(default=None, gt=0)
    agent_owner_id: int | None = Field(default=None, gt=0)
    agent_session_rate: int = Field(default=12, gt=0)
    agent_pair_rate: int = Field(default=30, gt=0)
    agent_sender_rate: int = Field(default=60, gt=0)
    agent_retry_seconds: float = Field(default=5, gt=0)
    miniapp_static: str | None = None
    docker_status_snapshot: Path | None = None
    kubernetes_status_snapshot: Path | None = None
    incident_diagnostics: bool = False

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        config = TomlConfigSettingsSource(settings_cls)
        if "grafana_auth_proxy" in config.toml_data:
            raise ValueError(
                "Replace grafana_auth_proxy in envoy.toml with GRAFANA_AUTH_PROXY_ENABLED in .env"
            )
        misplaced = {
            name
            for name, field in settings_cls.model_fields.items()
            if field.annotation in (SecretStr, SecretStr | None) and name in config.toml_data
        }
        if misplaced:
            names = ", ".join(sorted(misplaced))
            raise ValueError(f"Set {names} through the environment or .env instead of envoy.toml")

        environment = configured_secrets(settings_cls, dotenv_settings, env_settings)
        for source in (env_settings, dotenv_settings):
            if (
                isinstance(source, EnvSettingsSource)
                and (enabled := source.env_vars.get("grafana_auth_proxy_enabled")) is not None
            ):
                environment["grafana_auth_proxy"] = enabled
                break
        defaults = grafana_metrics_defaults(env_settings, dotenv_settings)
        return (
            init_settings,
            InitSettingsSource(settings_cls, environment),
            config,
            InitSettingsSource(settings_cls, defaults),
        )

    @model_validator(mode="before")
    @classmethod
    def ignore_legacy_token_budget(cls, data: object) -> object:
        if isinstance(data, dict) and "llm_daily_token_budget" in data:
            return {key: value for key, value in data.items() if key != "llm_daily_token_budget"}
        return data

    @field_validator("grafana_url")
    @classmethod
    def grafana_dashboard_url(cls, value: HttpUrl | None) -> HttpUrl | None:
        if value is not None and (value.scheme != "https" or value.username or value.password):
            raise ValueError("Grafana URL must use HTTPS without embedded credentials")
        return value

    @model_validator(mode="after")
    def grafana_proxy_requires_url(self) -> Self:
        if self.grafana_auth_proxy and self.grafana_url is None:
            raise ValueError("GRAFANA_AUTH_PROXY_ENABLED requires grafana_url")
        return self

    @field_validator("default_timezone")
    @classmethod
    def known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError, ValueError:
            raise ValueError("Unknown timezone") from None
        return value

    @field_validator("agent_key", "master_key")
    @classmethod
    def valid_key(cls, value: SecretStr) -> SecretStr:
        try:
            raw = bytes.fromhex(value.get_secret_value())
        except ValueError:
            raise ValueError("Key must contain 32 bytes encoded as hexadecimal") from None
        if len(raw) != 32:
            raise ValueError("Key must contain 32 bytes encoded as hexadecimal")
        return value

    @field_validator("global_rate", "per_chat_rate", "max_retry_after")
    @classmethod
    def finite_rate(cls, value: float) -> float:
        if not isfinite(value):
            raise ValueError("Rate must be finite")
        return value

    @model_validator(mode="after")
    def required_secrets(self) -> Self:
        if self.journal_store == "postgres" and self.database_url is None:
            raise ValueError("ENVOY_DATABASE_URL is required for postgres")
        if self.telegram_transport == "aiogram" and self.bot_token is None:
            raise ValueError("ENVOY_BOT_TOKEN is required for aiogram")
        return self


def configured_secrets(
    settings_cls: type[BaseModel], *sources: PydanticBaseSettingsSource
) -> dict[str, str]:
    return {
        name: value
        for source in sources
        for name, field in settings_cls.model_fields.items()
        if field.annotation in (SecretStr, SecretStr | None)
        if isinstance(value := source.get_field_value(field, name)[0], str)
    }
