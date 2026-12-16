import pytest
from aiohttp import web

from envoy.app.bootstrap import build_application
from envoy.domain.telegram import BusinessConnection, BusinessMessageUpdate
from tests.integration.test_bootstrap_swap import settings


@pytest.fixture
async def business_bot(aiohttp_server):
    connection = {
        "id": "missing",
        "user": {"id": 42},
        "user_chat_id": 42,
        "is_enabled": True,
        "rights": {"can_reply": True},
    }
    lookups = []
    replies = []

    async def telegram(request):
        params = await request.post()
        if request.match_info["method"] == "getBusinessConnection":
            lookups.append(params["business_connection_id"])
            if not connection:
                return web.json_response(
                    {"ok": False, "error_code": 400, "description": "Not found"}, status=400
                )
            result = connection
        elif request.match_info["method"] == "sendRichMessage":
            replies.append(int(params["chat_id"]))
            result = {"message_id": 1, "chat": {"id": 42}, "rich_message": {"blocks": []}}
        else:
            return web.json_response(
                {"ok": False, "error_code": 404, "description": "Unexpected method"}, status=404
            )
        return web.json_response({"ok": True, "result": result})

    api = web.Application()
    api.router.add_post("/bot123456:TEST/{method}", telegram)
    app = build_application(
        settings(
            telegram_transport="aiogram",
            telegram_api_base=await aiohttp_server(api),
            bot_token="123456:TEST",
            owner_ids={42},
        )
    )
    try:
        yield app.pipeline, connection, lookups, replies
    finally:
        await app.close()


async def test_missing_connection_recovers_and_handles_first_command(business_bot):
    pipeline, _, lookups, replies = business_bot
    await pipeline.processor.process(BusinessMessageUpdate(1, "missing", 99, 42, text="/envoy"))
    assert replies == [42]
    assert await pipeline.stores.connections.get("missing") == BusinessConnection(
        "missing", 42, 42, {"can_reply": True}
    )
    stop = BusinessMessageUpdate(2, "missing", 99, 42, text="/stop")
    assert await pipeline.processor.is_priority_stop(stop)
    await pipeline.processor.process(stop)
    assert lookups == ["missing"]


@pytest.mark.parametrize("change", [{"id": "other"}, {"is_enabled": False}, {"user": {}}, None])
async def test_unverified_connection_cannot_start_dialog(business_bot, change):
    pipeline, connection, lookups, replies = business_bot
    if change is None:
        connection.clear()
    else:
        connection.update(change)
    await pipeline.processor.process(BusinessMessageUpdate(1, "missing", 99, 42, text="/envoy"))
    assert lookups == ["missing"]
    assert replies == []
    assert await pipeline.stores.connections.get("missing") is None
    assert await pipeline.stores.connections.get("other") is None


async def test_disabled_connection_is_not_reactivated(business_bot):
    pipeline, _, lookups, replies = business_bot
    await pipeline.stores.connections.upsert(BusinessConnection("missing", 42, 42, enabled=False))
    await pipeline.processor.process(BusinessMessageUpdate(1, "missing", 99, 42, text="/envoy"))
    assert lookups == replies == []


async def test_counterpart_does_not_become_owner_during_recovery(business_bot):
    pipeline, _, lookups, replies = business_bot
    await pipeline.processor.process(BusinessMessageUpdate(1, "missing", 99, 99, text="/envoy"))
    assert lookups == ["missing"]
    assert replies == []
    stored = await pipeline.stores.connections.get("missing")
    assert stored.owner_user_id == 42


async def test_stop_can_restore_missing_connection(business_bot):
    pipeline, _, lookups, _ = business_bot
    stop = BusinessMessageUpdate(1, "missing", 99, 42, text="/stop")
    await pipeline.processor.process(stop)
    assert lookups == ["missing"]
    assert await pipeline.processor.is_priority_stop(stop)
