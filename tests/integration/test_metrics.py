import aiohttp
from aiohttp import web

from envoy.caila_service import create_caila_app
from envoy.llm.caila import CAILA_ROUTE
from envoy.llm.caila_traffic import CailaTraffic


async def test_caila_scrape_exposes_numeric_usage_without_payload(
    aiohttp_server, tmp_path, unused_tcp_port
) -> None:
    async def complete(request):
        return web.json_response(
            {
                "usage": {
                    "prompt_tokens": 13,
                    "completion_tokens": 7,
                    "total_tokens": 20,
                    "prompt_tokens_details": {"cached_tokens": 3},
                    "completion_tokens_details": {"reasoning_tokens": 2},
                }
            }
        )

    upstream = web.Application()
    upstream.router.add_post(CAILA_ROUTE, complete)
    upstream_url = await aiohttp_server(upstream)
    traffic = CailaTraffic(tmp_path / "caila.sqlite3")
    traffic.initialize()
    app = create_caila_app(upstream_url + CAILA_ROUTE, "key", traffic, metrics_port=unused_tcp_port)
    service_url = await aiohttp_server(app)
    metrics_url = f"http://127.0.0.1:{unused_tcp_port}"
    async with aiohttp.ClientSession() as client:
        for base_url in [metrics_url, service_url]:
            async with client.get(base_url + "/metrics") as response:
                if base_url == metrics_url:
                    before = await response.text()
                assert response.status == (200 if base_url == metrics_url else 404)
        async with client.post(service_url + CAILA_ROUTE, data=b"sensitive prompt") as response:
            assert response.status == 200
        async with client.get(metrics_url + "/metrics") as response:
            assert response.status == 200
            assert response.content_type == "text/plain"
            body = await response.text()
        async with client.post(metrics_url + CAILA_ROUTE) as response:
            assert response.status == 404

    def value(exposition, metric):
        return next(
            (float(line.split()[1]) for line in exposition.splitlines() if line.startswith(metric)),
            0,
        )

    for kind, count in [
        ("prompt", 13),
        ("completion", 7),
        ("total", 20),
        ("cached_prompt", 3),
        ("reasoning", 2),
    ]:
        metric = f'envoy_caila_tokens_total{{kind="{kind}"}} '
        assert value(body, metric) - value(before, metric) == count
    assert "sensitive prompt" not in body
    assert "process_cpu_seconds_total" in body
