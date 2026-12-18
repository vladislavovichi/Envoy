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
