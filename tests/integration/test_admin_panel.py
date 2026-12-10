import asyncio
import json
from datetime import UTC, datetime, timedelta

import aiohttp
import pytest

from envoy.app.bootstrap import build_application
from envoy.app.miniapp import sign_init_data
from envoy.app.settings import Settings
from envoy.domain.telegram import CallbackUpdate, MessageUpdate
from envoy.persistence.summary_settings import PgSummarySettings


def settings(**kwargs):
    return Settings(
        _env_file=None,
        caila_api_key="test-key",
        agent_key="11" * 32,
        master_key="22" * 32,
        global_rate=10000,
        per_chat_rate=10000,
        **kwargs,
    )


TOKEN = "123456:TEST"
PANEL_URL = "https://envoy.example.org/app/?lang=ru&view=admin"


def authorization(user_id, *, age=timedelta()):
    data = sign_init_data(
        {
            "user": json.dumps({"id": user_id}),
            "auth_date": str(int((datetime.now(UTC) - age).timestamp())),
        },
        TOKEN,
    )
    return {"Authorization": f"tma {data}"}


async def test_miniapp_admin_rights_and_live_settings(unused_tcp_port_factory) -> None:
    miniapp_port, metrics_port = unused_tcp_port_factory(), unused_tcp_port_factory()
    app = build_application(
        settings(
            owner_ids={42},
            bot_token=TOKEN,
            miniapp_port=miniapp_port,
            metrics_port=metrics_port,
            miniapp_url="https://envoy.example.org/app/?lang=ru#draft",
            grafana_url="https://monitor.example.org/d/envoy",
            summary_hour=18,
        )
    )
    processor = app.pipeline.processor
    transport = app.updates
    task = asyncio.create_task(app.runtime.run())
    endpoint = f"http://127.0.0.1:{miniapp_port}/miniapp/admin/settings"
    try:
        await processor.process(CallbackUpdate(1, "1", 42, 42, None, "personal:admin_invite"))
        command = transport.sent[-1].message.text.splitlines()[-1]
        await processor.process(MessageUpdate(2, 43, 43, text=command))
        await processor.process(CallbackUpdate(3, "3", 43, 43, None, "personal:settings"))
        assert any(
            button.web_app_url == PANEL_URL
            for row in transport.sent[-1].reply_markup.buttons
            for button in row
        )
        await processor.process(CallbackUpdate(4, "4", 99, 99, None, "personal:settings"))
        assert all(
            button.web_app_url != PANEL_URL
            for row in transport.sent[-1].reply_markup.buttons
            for button in row
        )

        async with aiohttp.ClientSession() as client:

            async def request(method="GET", headers=None, body=None):
                async with client.request(method, endpoint, headers=headers, json=body) as response:
                    payload = await response.json() if response.status == 200 else None
                    return response.status, payload

            assert await request() == (401, None)
            assert await request(headers=authorization(42, age=timedelta(hours=2))) == (401, None)
            assert await request(headers=authorization(99)) == (403, None)
            assert await request("PATCH", authorization(99), {"summary_hour": 7}) == (403, None)
            status, state = await request(headers=authorization(43))
            assert status == 200
            assert state["summary_hour"] == 18
            assert state["grafana_url"] == "https://monitor.example.org/d/envoy"
            for body in [{"summary_hour": 24}, {"summary_enabled": "false"}, {"owner_ids": [99]}]:
                assert await request("PATCH", authorization(42), body) == (400, None)
            status, state = await request(
                "PATCH", authorization(43), {"summary_hour": 7, "summary_enabled": False}
            )
            assert status == 200
            assert state["summary_hour"] == 7
            assert state["summary_enabled"] is False
            assert await request(headers=authorization(42)) == (200, state)
            async with client.get(f"http://127.0.0.1:{metrics_port}/metrics") as response:
                assert response.status == 200
                exposition = await response.text()
            assert 'component="admin",operation="settings_write",outcome="ok"' in exposition
            assert (
                'component="telegram_update",operation="callback",outcome="handled"' in exposition
            )
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await app.close()


@pytest.mark.parametrize("grafana_url", ["http://monitor.example.org", "https://a:b@example.org"])
def test_grafana_url_must_be_https_and_have_no_credentials(grafana_url) -> None:
    with pytest.raises(ValueError, match="grafana_url"):
        settings(grafana_url=grafana_url)


async def test_postgres_summary_overrides_survive_restart_and_concurrent_updates(
    pg_session_factory,
) -> None:
    store = PgSummarySettings(pg_session_factory)
    assert await store.get() == {}
    await asyncio.gather(
        store.update({"summary_enabled": False}),
        store.update({"summary_hour": 7}),
    )
    reopened = PgSummarySettings(pg_session_factory)
    assert await reopened.get() == {"summary_enabled": False, "summary_hour": 7}
