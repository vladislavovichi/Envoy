from math import isfinite
from typing import Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import (
    BaseSettings,
    InitSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        toml_file="envoy.toml",
        env_prefix="ENVOY_",
        env_ignore_empty=True,
        hide_input_in_errors=True,
    )
    journal_store: str = "memory"
    telegram_transport: str = "fake"
    database_url: SecretStr | None = None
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
    llm: str = "fake"
    llm_model: str = "claude-opus-5-5"
    anthropic_api_key: SecretStr | None = None
    caila_api_key: SecretStr | None = None
    llm_daily_token_budget: int = Field(default=200_000, gt=0)
    inbound_max_text_length: int = Field(default=2000, gt=0)
    inbound_rate_per_minute: int = Field(default=20, gt=0)
    owner_view: Literal["text", "widget"] = "text"
    widget_topic_links: Literal["direct", "request"] = "request"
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
    miniapp_host: str = "127.0.0.1"
    miniapp_port: int | None = Field(default=None, ge=1, le=65535)
    miniapp_static: str | None = None
    miniapp_url: str | None = None

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        secret_fields = {
            name: field
            for name, field in settings_cls.model_fields.items()
            if field.annotation in (SecretStr, SecretStr | None)
        }
        config = TomlConfigSettingsSource(settings_cls)
        misplaced = secret_fields.keys() & config.toml_data.keys()
        if misplaced:
            names = ", ".join(sorted(misplaced))
            raise ValueError(f"Set {names} through the environment or .env instead of envoy.toml")

        secrets = {
            name: value
            for source in (dotenv_settings, env_settings)
            for name, field in secret_fields.items()
            if (value := source.get_field_value(field, name)[0]) is not None
        }
        return init_settings, InitSettingsSource(settings_cls, secrets), config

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
        if self.llm == "anthropic" and self.anthropic_api_key is None:
            raise ValueError("ENVOY_ANTHROPIC_API_KEY is required for anthropic")
        if self.llm == "caila" and self.caila_api_key is None:
            raise ValueError("ENVOY_CAILA_API_KEY is required for caila")
        return self
