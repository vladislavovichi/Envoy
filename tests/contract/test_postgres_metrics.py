import aiohttp
from prometheus_client.parser import text_string_to_metric_families
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from envoy.observability.metrics import metrics_app
from envoy.observability.postgres import collect_postgres_metrics


async def test_postgres_scrape_reports_statistics_and_clears_them_on_failure(
    pg_url, aiohttp_server
) -> None:
    engine = create_async_engine(pg_url)
    denied = create_async_engine(
        make_url(pg_url).set(username="envoy_metrics_nonexistent_test_user")
    )
    active = engine

    async def collect() -> None:
        await collect_postgres_metrics(active)

    server = await aiohttp_server(metrics_app(collect))
    try:
        async with aiohttp.ClientSession() as client:
            async with client.get(f"{server}/metrics") as response:
                assert response.status == 200
                healthy = {
                    sample.name: sample.value
                    for metric in text_string_to_metric_families(await response.text())
                    for sample in metric.samples
                }
                assert healthy["envoy_postgres_up"] == 1
                assert healthy["envoy_postgres_database_connections"] >= 1
                assert healthy["envoy_postgres_database_size_bytes"] > 0

            active = denied
            async with client.get(f"{server}/metrics") as response:
                assert response.status == 200
                unhealthy = await response.text()
                assert "envoy_postgres_up 0.0" in unhealthy
                assert "envoy_postgres_database_connections NaN" in unhealthy
                assert "envoy_postgres_database_size_bytes NaN" in unhealthy
    finally:
        await engine.dispose()
        await denied.dispose()


async def test_inbox_metrics_distinguish_idle_stalled_and_draining(
    pg_engine, pg_session_factory, fake_bot_api, monkeypatch
) -> None:
    import asyncio
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import update

    from envoy.app.runtime import Runtime
    from envoy.crypto.aead import ContentCipher
    from envoy.observability.metrics import INBOX_PROGRESS
    from envoy.observability.postgres import WORK_STATS, collect_work_metrics
    from envoy.persistence.models import TelegramInboxRow
    from envoy.persistence.update_inbox import PgUpdateInbox
    from envoy.ports.rng import SeededRng
    from envoy.telegram.adapter import AiogramAdapter
    from tests.integration.test_session_flow_fake_tg import started

    harness = await started()
    inbox = PgUpdateInbox(pg_session_factory, ContentCipher(SeededRng(42)), bytes(32))
    adapter = AiogramAdapter("123456:TEST", fake_bot_api.base_url, inbox)
    runtime = Runtime(adapter, harness.pipeline.processor, None, None, harness.clock)
    occupied, release, completed = asyncio.Event(), asyncio.Event(), asyncio.Event()
    real_complete = inbox.complete

    async def stall(update, admission=None):
        occupied.set()
        await release.wait()

    async def complete(bot_id, entry, *, supersede=False):
        await real_complete(bot_id, entry, supersede=supersede)
        completed.set()

    monkeypatch.setattr(harness.pipeline.processor, "process", stall)
    monkeypatch.setattr(inbox, "complete", complete)

    def sample(name):
        return WORK_STATS[name].collect()[0].samples[0].value

    await collect_work_metrics(pg_engine)
    assert sample("inbox_depth") == sample("inbox_age") == sample("job_age") == 0
    before = INBOX_PROGRESS.collect()[0].samples[0].value
    fake_bot_api.inject_business_message("conn", 81, 92, "test", update_id=700)
    try:
        async with asyncio.TaskGroup() as group:
            task = group.create_task(runtime._updates())
            try:
                async with asyncio.timeout(5):
                    await occupied.wait()
                    async with pg_session_factory.begin() as db:
                        await db.execute(
                            update(TelegramInboxRow).values(
                                received_at=datetime.now(UTC) - timedelta(minutes=3)
                            )
                        )
                    await collect_work_metrics(pg_engine)
                    assert sample("inbox_depth") == 1
                    assert sample("inbox_age") >= 180
                    assert INBOX_PROGRESS.collect()[0].samples[0].value == before
                    release.set()
                    await completed.wait()
                    await collect_work_metrics(pg_engine)
                    assert sample("inbox_depth") == sample("inbox_age") == 0
                    assert INBOX_PROGRESS.collect()[0].samples[0].value > before
            finally:
                task.cancel()
    finally:
        await adapter.close()
