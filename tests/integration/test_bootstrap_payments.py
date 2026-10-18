import pytest

from envoy.app.bootstrap import build_application
from envoy.app.settings import Settings


def settings(**changes: object) -> Settings:
    values: dict[str, object] = {
        "agent_key": "11" * 32,
        "master_key": "22" * 32,
        "caila_api_key": "test-key",
        "agent_protocol": True,
        "agent_bot_id": 501,
        "agent_owner_id": 1,
        "owner_ids": frozenset({1}),
    }
    return Settings(_env_file=None, **{**values, **changes})  # type: ignore[arg-type]


async def test_payments_are_off_by_default_and_disputes_still_work() -> None:
    application = build_application(settings())
    try:
        assert application.pipeline.processor.payments is None
        assert application.pipeline.processor.disputes is not None
    finally:
        await application.close()


async def test_the_fake_provider_adds_no_stars_commands() -> None:
    application = build_application(settings(payment_provider="fake", arbiter_user_id=9))
    try:
        assert application.pipeline.processor.payments is None
    finally:
        await application.close()


def test_stars_without_a_stars_transport_fails_at_start() -> None:
    with pytest.raises(ValueError, match="needs a Telegram transport with Stars"):
        build_application(settings(payment_provider="stars"))
