import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from stat import S_IMODE

import pytest
from aiohttp import web
from structlog.testing import capture_logs

from envoy.llm.caila import CailaLanguageModel
from envoy.llm.ports import LanguageModelError, StructuredRequest
from envoy.llm.translator import IntentWire
from tests.support.caila import tool_response


async def test_caila_cli_records_complete_upstream_exchanges(tmp_path, monkeypatch, aiohttp_server):
    monkeypatch.chdir(tmp_path)
    for name in os.environ:
        if name.startswith("ENVOY_"):
            monkeypatch.delenv(name)
    requests = []
    accepted = tool_response('{"kind":"accept"}') | {
        "usage": {"prompt_tokens": 25, "completion_tokens": 7, "total_tokens": 32}
    }
    rejected = '{ "error": "quota", "error": "rate limited" }'
    large_text = "я" * (512 * 1024)

    async def upstream(request):
        requests.append((request.headers["Authorization"], await request.text()))
        if len(requests) == 1:
            return web.json_response(accepted)
        if len(requests) == 3:
            request.transport.close()
        return web.Response(text=rejected, status=429, content_type="application/json")

    app = web.Application(client_max_size=0)
    app.router.add_post("/complete", upstream)
    endpoint = await aiohttp_server(app)
    await asyncio.to_thread(
        Path("envoy.toml").write_text, f'caila_endpoint = "{endpoint}/complete"\n'
    )
    await asyncio.to_thread(Path(".env").write_text, "ENVOY_CAILA_API_KEY=example-upstream-key\n")

    async def cli(*args):
        result = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-m", "envoy", *args],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout

    try:
        await cli("up", "caila")
        assert "running" in await cli("status", "caila")
        model = CailaLanguageModel(
            None,
            timeout=5,
            model="test-model",
            socket_path=".envoy/caila/socket",
        )
        try:
            request = StructuredRequest("system", "Да, согласен", IntentWire, 256)
            assert (await model.complete(request)).kind == "accept"
            await cli("restart", "caila")
            with pytest.raises(LanguageModelError, match="HTTP 429"):
                await model.complete(StructuredRequest("system", large_text, IntentWire, 256))
            with capture_logs() as logs, pytest.raises(LanguageModelError, match="HTTP 502"):
                await model.complete(request)
        finally:
            await model.close()

        exported = await cli("caila", "export")
        assert "example-upstream-key" not in exported
        first, second, third = map(json.loads, exported.splitlines())
        assert first["request"] == requests[0][1]
        assert json.loads(first["request"])["messages"][1]["content"] == "Да, согласен"
        assert json.loads(first["response"]) == accepted
        assert first["status"] == 200
        assert first["duration_ms"] >= 0
        assert second["request"] == requests[1][1]
        assert second["response"] == rejected
        assert second["status"] == 429
        assert third["status"] is None
        assert third["error"]
        failure, exchange = logs
        assert failure["event"] == "model_exchange_failed"
        assert failure["response_status"] == 502
        assert exchange["outcome"] == "transport_error"
        assert exchange["response_status"] == 502
        assert exchange["error"] == third["error"]
        assert {key for key, _ in requests} == {"example-upstream-key"}
        assert (
            S_IMODE((await asyncio.to_thread(Path(".envoy/caila.sqlite3").stat)).st_mode) == 0o600
        )
    finally:
        await cli("stop", "caila")

    assert "stopped" in await cli("status", "caila")
