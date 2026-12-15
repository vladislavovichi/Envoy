import asyncio
import os
from uuid import uuid4

import pytest
from testcontainers.community.redis import RedisContainer

from envoy.app.dialogs import DialogMachine, DialogStopped
from envoy.app.meeting_input import MeetingInput
from envoy.observability.metrics import metrics_app
from envoy.persistence.dialog_state import RedisDialogState


@pytest.fixture(scope="module")
def redis_url():
    if url := os.environ.get("ENVOY_TEST_REDIS_URL"):
        yield url
        return
    with RedisContainer("redis:7-alpine") as container:
        yield f"redis://{container.get_container_host_ip()}:{container.get_exposed_port(6379)}/0"


async def test_workers_share_stop_and_release_the_dialog(redis_url, aiohttp_server):
    from aiohttp import ClientSession

    namespace = uuid4().hex
    first = RedisDialogState(redis_url, namespace)
    second = RedisDialogState(redis_url, namespace)
    worker = DialogMachine(first)
    controller = DialogMachine(second)
    chat = ("connection", 42)
    started = asyncio.Event()
    revoked = asyncio.Event()

    async def work():
        async with worker.work(chat):
            started.set()
            try:
                await asyncio.Future()
            finally:
                revoked.set()

    async def expect_stop():
        with pytest.raises(DialogStopped):
            await work()

    try:
        async with asyncio.timeout(5), asyncio.TaskGroup() as group:
            group.create_task(expect_stop())
            await started.wait()
            async with controller.stop(chat):
                assert revoked.is_set()
                with pytest.raises(TimeoutError):
                    async with asyncio.timeout(0.05), worker.work(chat):
                        pytest.fail("A worker started during stop")
            async with worker.work(chat):
                pass

        address = await aiohttp_server(metrics_app(first.collect_metrics))
        async with ClientSession() as session, session.get(f"{address}/metrics") as response:
            assert response.status == 200
            metrics = await response.text()
        assert "envoy_redis_up 1.0" in metrics
        assert "envoy_redis_memory_used_bytes " in metrics
        assert 'component="redis",operation="renew_work",outcome="stopped"' in metrics
    finally:
        await first.close()
        await second.close()


async def test_meeting_input_survives_workers_and_expires(redis_url):
    namespace = uuid4().hex
    first = RedisDialogState(redis_url, namespace)
    second = RedisDialogState(redis_url, namespace)
    state = MeetingInput(peer=42, revision=101, field="title")
    try:
        await first.set_input(7, state, ttl=30)
        await first.close()
        assert await second.get_input(7) == state
        assert await second.get_input(8) is None
        await second.clear_input(7)
        assert await second.get_input(7) is None

        await second.set_input(7, state, ttl=1)
        await asyncio.sleep(1.05)
        assert await second.get_input(7) is None
    finally:
        await first.close()
        await second.close()
