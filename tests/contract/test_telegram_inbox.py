import asyncio
from contextlib import aclosing

from aiohttp import ClientSession

from envoy.telegram.adapter import AiogramAdapter
from envoy.telegram.inbox import MemoryUpdateInbox


class UnavailableInbox(MemoryUpdateInbox):
    def __init__(self) -> None:
        super().__init__()
        self.write_started = asyncio.Event()
        self.writable = False

    async def put(self, bot_id, updates) -> None:
        self.write_started.set()
        if not self.writable:
            raise OSError("inbox unavailable")
        await super().put(bot_id, updates)


async def test_polling_replays_unfinished_update_after_telegram_ack(fake_bot_api) -> None:
    inbox = UnavailableInbox()
    fake_bot_api.inject_business_message("conn", 42, 42, "hello", update_id=77)
    adapter = AiogramAdapter("123456:TEST", fake_bot_api.base_url, inbox)
    try:
        async with asyncio.timeout(5), aclosing(adapter.deliveries()) as stream:
            delivery = asyncio.create_task(anext(stream))
            await inbox.write_started.wait()
            assert [int(call.params["offset"]) for call in fake_bot_api.calls] == [0]
            assert not delivery.done()
            inbox.writable = True
            assert (await delivery).update.update_id == 77

            fake_bot_api.inject_business_message("conn", 42, 42, "next", update_id=78)
            assert (await anext(stream)).update.update_id == 78
            assert [int(call.params["offset"]) for call in fake_bot_api.calls] == [0, 78]
    finally:
        await adapter.close()

    restarted = AiogramAdapter("123456:TEST", fake_bot_api.base_url, inbox)
    try:
        async with asyncio.timeout(5), aclosing(restarted.deliveries()) as stream:
            replay = await anext(stream)
            assert replay.update.update_id == 77
            await replay.acknowledge()
            replay = await anext(stream)
            assert replay.update.update_id == 78
            await replay.acknowledge()
        assert await inbox.pending(123456, 0) == []
    finally:
        await restarted.close()


async def test_webhook_waits_for_inbox_and_deduplicates_redelivery(aiohttp_server) -> None:
    inbox = UnavailableInbox()
    adapter = AiogramAdapter("123456:TEST", "http://unused", inbox)
    try:
        endpoint = await aiohttp_server(adapter.webhook_app("secret")) + "/webhook"
        async with ClientSession() as client:
            headers = {"X-Telegram-Bot-Api-Secret-Token": "secret"}
            async with client.post(endpoint, json={"update_id": 77}, headers=headers) as response:
                assert response.status == 503
            inbox.writable = True
            async with client.post(endpoint, json={"update_id": 77}, headers=headers) as response:
                assert response.status == 200
            async with asyncio.timeout(5), aclosing(adapter.deliveries()) as stream:
                delivery = await anext(stream)
                assert delivery.update.update_id == 77
                await delivery.acknowledge()
            async with client.post(endpoint, json={"update_id": 77}, headers=headers) as response:
                assert response.status == 200
        assert await inbox.pending(123456, 0) == []
    finally:
        await adapter.close()
