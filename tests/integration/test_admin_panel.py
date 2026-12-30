import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from importlib.metadata import version

import aiohttp
import pytest
from aiohttp import web

from envoy.app.bootstrap import build_application
from envoy.app.caila_models import CailaModels
from envoy.app.miniapp import sign_init_data
from envoy.app.settings import Settings
from envoy.app.system_status import SystemStatus
from envoy.caila_service import create_caila_app
from envoy.cli import run_application
from envoy.domain.ids import owner_for_user
from envoy.domain.telegram import CallbackUpdate, MessageUpdate
from envoy.llm.caila_traffic import CailaTraffic
from envoy.persistence.caila_model import PgCailaModelStore
from envoy.persistence.summary_settings import PgSummarySettings
from tests.support.caila import tool_response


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
APP_URL = "https://envoy.example.org/app/?lang=ru#draft"


def authorization(user_id, *, age=timedelta()):
    data = sign_init_data(
        {
            "user": json.dumps({"id": user_id}),
            "auth_date": str(int((datetime.now(UTC) - age).timestamp())),
        },
        TOKEN,
    )
    return {"Authorization": f"tma {data}"}


async def start_ready(app, monkeypatch):
    ready = asyncio.Event()
    original_updates = app.updates.updates

    async def updates():
        ready.set()
        async for update in original_updates():
            yield update

    monkeypatch.setattr(app.updates, "updates", updates)
    task = asyncio.create_task(app.runtime.run())
    try:
        await asyncio.wait_for(ready.wait(), timeout=5)
    except BaseException:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await app.close()
        raise
    return task


async def test_miniapp_admin_rights_and_live_settings(unused_tcp_port_factory, monkeypatch) -> None:
    monkeypatch.setenv("GRAFANA_AUTH_PROXY_ENABLED", "true")
    miniapp_port, metrics_port = unused_tcp_port_factory(), unused_tcp_port_factory()
    app = build_application(
        settings(
            owner_ids={42},
            bot_token=TOKEN,
            miniapp_port=miniapp_port,
            metrics_port=metrics_port,
            miniapp_url=APP_URL,
            grafana_url="https://monitor.example.org/d/envoy",
            summary_hour=18,
        )
    )
    processor = app.pipeline.processor
    transport = app.updates
    task = await start_ready(app, monkeypatch)
    endpoint = f"http://127.0.0.1:{miniapp_port}/miniapp/admin/settings"
    try:
        async with aiohttp.ClientSession() as client:
            async with client.post(
                endpoint.removesuffix("/settings") + "/invites",
                headers=authorization(42),
                json={"username": "next_admin"},
            ) as response:
                assert response.status == 200
                command = (await response.json())["command"]
            await processor.process(MessageUpdate(2, 43, 43, text=command, username="next_admin"))
            assert transport.sent[-1].message.text.startswith("Права администратора активированы")
            assert transport.sent[-1].reply_markup.buttons[0][0].web_app_url == APP_URL
            await processor.process(CallbackUpdate(3, "3", 43, 43, None, "personal:settings"))
            assert transport.sent[-1].reply_markup.buttons[0][0].web_app_url == APP_URL

            async def request(method="GET", headers=None, body=None):
                async with client.request(method, endpoint, headers=headers, json=body) as response:
                    payload = await response.json() if response.status == 200 else None
                    return response.status, payload

            assert await request() == (401, None)
            assert await request(headers=authorization(42, age=timedelta(hours=2))) == (401, None)
            assert await request(headers=authorization(99)) == (403, None)
            assert await request("PATCH", authorization(99), {"summary_hour": 7}) == (403, None)
            status_url = endpoint.removesuffix("/settings") + "/status"
            for method in ("HEAD", "GET"):
                async with client.request(method, status_url) as response:
                    assert response.status == 401
                async with client.request(
                    method, status_url, headers=authorization(99)
                ) as response:
                    assert response.status == 403
            async with client.head(status_url, headers=authorization(42)) as response:
                assert response.status == 200
                assert not await response.read()
            async with client.get(status_url, headers=authorization(43)) as response:
                assert response.status == 200
                assert response.headers["Cache-Control"] == "no-store"
                system = await response.json()
                assert system["server_version"] == version("envoy")
                assert system["services"] == {
                    "telegram": "disabled",
                    "postgres": "disabled",
                    "redis": "disabled",
                }
                assert system["containers"] == {"state": "disabled"}
            status, state = await request(headers=authorization(43))
            assert status == 200
            assert state["summary_hour"] == 18
            assert state["grafana_url"] == "https://monitor.example.org/d/envoy"
            assert state["grafana_auth_proxy"] is True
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


async def test_cli_miniapp_reports_local_docker_status(
    tmp_path, monkeypatch, unused_tcp_port_factory
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    docker = tmp_path / "docker"
    docker.write_text("#!/bin/sh\nexec cat docker-status.jsonl\n")
    docker.chmod(0o700)
    project_id = sha256(os.fsencode(tmp_path.resolve())).hexdigest()[:16]
    port = unused_tcp_port_factory()
    task = asyncio.create_task(
        run_application(
            settings(
                owner_ids={42},
                bot_token=TOKEN,
                miniapp_port=port,
                metrics_port=unused_tcp_port_factory(),
            )
        )
    )
    try:
        async with aiohttp.ClientSession() as client:
            url = f"http://127.0.0.1:{port}/miniapp/admin/status"

            async def container_status():
                async with client.get(url, headers=authorization(42)) as response:
                    assert response.status == 200
                    return (await response.json())["containers"]

            async with asyncio.timeout(5):
                while True:
                    try:
                        unavailable = await container_status()
                        break
                    except aiohttp.ClientConnectorError:
                        if task.done():
                            await task
                        await asyncio.sleep(0.01)
            assert unavailable == {"state": "unavailable"}

            rows = [
                ["redis-1", f"envoy-redis-{project_id}", "redis", "False", "running", "Up"],
                [
                    "postgres-1",
                    f"envoy-db-{project_id}",
                    "postgres",
                    "False",
                    "running",
                    "Up (unhealthy)",
                ],
                ["job", f"envoy-db-{project_id}", "postgres", "True", "exited", "Exited (0)"],
                ["other", "envoy-db-other", "postgres", "False", "running", "Up (healthy)"],
            ]
            (tmp_path / "docker-status.jsonl").write_text(
                "\n".join(json.dumps(row) for row in rows)
            )
            status = await container_status()
            assert status["state"] == "available"
            assert status["items"] == [
                {
                    "name": "postgres-1",
                    "service": "postgres",
                    "state": "running",
                    "health": "unhealthy",
                    "completed": False,
                },
                {
                    "name": "redis-1",
                    "service": "redis",
                    "state": "running",
                    "health": None,
                    "completed": False,
                },
            ]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_system_status_reports_independent_failures_and_snapshot_age(tmp_path) -> None:
    async def up() -> bool:
        return True

    async def down() -> bool:
        raise ConnectionError("private connection details")

    path = tmp_path / "containers.json"
    status = SystemStatus(telegram=up, postgres=down, redis=up, containers=path)
    container = {
        "name": "envoy-app-1",
        "service": "app",
        "state": "restarting",
        "health": None,
        "completed": False,
    }

    def snapshot(at: datetime) -> None:
        path.write_text(json.dumps({"checked_at": at.isoformat(), "containers": [container]}))

    now = datetime.now(UTC)
    snapshot(now)
    assert (await status.check())["containers"] == {
        "state": "available",
        "checked_at": now.isoformat(),
        "items": [container],
    }
    snapshot(now - timedelta(minutes=1))
    stale = await status.check()
    assert stale["services"] == {"telegram": "up", "postgres": "down", "redis": "up"}
    assert stale["containers"] == {"state": "unavailable"}
    path.write_text("{")
    assert (await status.check())["containers"] == {"state": "unavailable"}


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


async def test_caila_selection_survives_restart_and_falls_back_when_removed(pg_session_factory):
    models = CailaModels(PgCailaModelStore(pg_session_factory), "first", ("first", "second"))
    assert await models.current() == "first"
    await models.store.set("second")
    reopened = PgCailaModelStore(pg_session_factory)
    assert await CailaModels(reopened, "first", ("first", "second")).current() == "second"
    assert await CailaModels(reopened, "first", ("first", "third")).current() == "first"


@pytest.mark.parametrize("use_socket", [False, True])
async def test_admin_model_switch(
    use_socket, tmp_path, unused_tcp_port, monkeypatch, aiohttp_server
) -> None:
    default, terra, deepseek = "claude-haiku-5-5", "gpt-6.1-terra", "deepseek-flash"
    qwen = "qwen/qwen4-35b-a3b"
    observed = []

    async def upstream(request):
        body = await request.json()
        observed.append(
            (body["model"], request.headers["Authorization"], request.headers.get("X-Mlp-Provider"))
        )
        assert body["tool_choice"]["function"]["name"] == "parse"
        return web.json_response(tool_response('{"template":"meeting"}'))

    upstream_app = web.Application()
    upstream_app.router.add_post("/complete", upstream)
    endpoint = f"{await aiohttp_server(upstream_app)}/complete"
    socket = str(tmp_path / "caila.sock") if use_socket else None
    proxy = None
    if socket is not None:
        traffic = CailaTraffic(tmp_path / "traffic.sqlite3")
        traffic.initialize()
        proxy = web.AppRunner(create_caila_app(endpoint, "test-key", traffic))
        await proxy.setup()
        await web.UnixSite(proxy, socket).start()

    app = build_application(
        settings(
            owner_ids={42},
            bot_token=TOKEN,
            miniapp_port=unused_tcp_port,
            caila_endpoint=endpoint,
            caila_model=default,
        ),
        caila_socket=socket,
    )
    task = await start_ready(app, monkeypatch)
    base = f"http://127.0.0.1:{unused_tcp_port}/miniapp/admin/settings"
    try:
        async with aiohttp.ClientSession() as client:

            async def select(body, user=None):
                headers = None if user is None else authorization(user)
                async with client.patch(f"{base}/model", json=body, headers=headers) as res:
                    return res.status

            async def complete():
                await app.pipeline.owner_flow.on_text(owner_for_user(42), 42, "Встреча в среду")

            async with client.get(base, headers=authorization(42)) as res:
                assert (await res.json())["caila"] == {
                    "model": default,
                    "available": [default, terra, deepseek, qwen],
                }
            await complete()
            assert await select({"model": terra}) == 401
            assert await select({"model": terra}, 99) == 403
            assert await select({"model": "unlisted"}, 42) == 400
            assert await select({"model": terra, "provider": "other"}, 42) == 400
            for model in (terra, deepseek, qwen, default):
                assert await select({"model": model}, 42) == 200
                async with client.get(base, headers=authorization(42)) as res:
                    assert (await res.json())["caila"]["model"] == model
                await complete()
        assert observed == [
            (default, "Bearer test-key", "anthropic"),
            (terra, "Bearer test-key", "openai"),
            (deepseek, "Bearer test-key", "deepseek"),
            (qwen, "Bearer test-key", "openrouter"),
            (default, "Bearer test-key", "anthropic"),
        ]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await app.close()
        if proxy is not None:
            await proxy.cleanup()


async def test_admin_picker_grants_and_revokes_without_a_mandate(unused_tcp_port) -> None:
    from envoy.telegram.mapping import map_update

    app = build_application(settings(owner_ids={42}, bot_token=TOKEN, miniapp_port=unused_tcp_port))
    processor = app.pipeline.processor
    task = asyncio.create_task(app.runtime.run())
    base = f"http://127.0.0.1:{unused_tcp_port}/miniapp/admin"
    try:
        for i, user in enumerate((55, 56), start=1):
            await processor.process(
                map_update(
                    {
                        "update_id": i,
                        "message": {
                            "chat": {"id": user, "type": "private"},
                            "from": {"id": user, "first_name": "Аня", "username": f"anna{user}"},
                            "text": "/start",
                        },
                    }
                )
            )
        async with aiohttp.ClientSession() as client:
            owner = authorization(42)
            candidate = authorization(55)
            url = base + "/users"
            async with client.get(url) as res:
                assert res.status == 401
            async with client.get(url, headers=candidate) as res:
                assert res.status == 403
            async with client.get(url, headers=owner, params={"q": "@Anna55"}) as res:
                assert res.status == 200
                users = (await res.json())["users"]
                assert users == [{"user_id": 55, "name": "Аня", "username": "anna55"}]
            async with client.put(url + "/55", headers=candidate) as res:
                assert res.status == 403
            async with client.put(url + "/999", headers=owner) as res:
                assert res.status == 404
            async with client.put(url + "/55", headers=owner) as res:
                assert res.status == 200
            async with client.get(base + "/settings", headers=candidate) as res:
                assert res.status == 200
            async with client.get(url + "?admins=1", headers=owner) as res:
                assert (await res.json())["users"] == users
            async with client.get(url, headers=owner) as res:
                assert [u["user_id"] for u in (await res.json())["users"]] == [56]
            for protected in (42, 55):
                async with client.delete(url + f"/{protected}", headers=candidate) as res:
                    assert res.status == 403
            async with client.delete(url + "/55", headers=owner) as res:
                assert res.status == 200
            async with client.get(base + "/settings", headers=candidate) as res:
                assert res.status == 403
            async with client.put(url + "/56", headers=candidate) as res:
                assert res.status == 403
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await app.close()


async def test_reset_admin_invites_keeps_current_admins(unused_tcp_port, monkeypatch) -> None:
    app = build_application(settings(owner_ids={42}, bot_token=TOKEN, miniapp_port=unused_tcp_port))
    processor = app.pipeline.processor
    task = await start_ready(app, monkeypatch)
    base = f"http://127.0.0.1:{unused_tcp_port}/miniapp/admin"

    async def invite(client, username):
        async with client.post(
            base + "/invites", headers=authorization(42), json={"username": username}
        ) as res:
            assert res.status == 200
            return (await res.json())["command"]

    try:
        async with aiohttp.ClientSession() as client:
            await processor.process(
                MessageUpdate(
                    2, 43, 43, username="next_admin", text=await invite(client, "next_admin")
                )
            )
            old = await invite(client, "other_admin")
            async with client.delete(base + "/invites", headers=authorization(44)) as res:
                assert res.status == 403
            async with client.delete(base + "/invites", headers=authorization(43)) as res:
                assert res.status == 200
            await processor.process(MessageUpdate(4, 44, 44, username="other_admin", text=old))
            async with client.get(base + "/settings", headers=authorization(44)) as res:
                assert res.status == 403
            async with client.get(base + "/settings", headers=authorization(43)) as res:
                assert res.status == 200
            await processor.process(
                MessageUpdate(
                    6, 44, 44, username="other_admin", text=await invite(client, "other_admin")
                )
            )
            async with client.get(base + "/settings", headers=authorization(44)) as res:
                assert res.status == 200
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await app.close()


async def test_username_invite_only_grants_matching_account_then_revokes(
    unused_tcp_port, monkeypatch
):
    app = build_application(settings(owner_ids={42}, bot_token=TOKEN, miniapp_port=unused_tcp_port))
    processor = app.pipeline.processor
    task = await start_ready(app, monkeypatch)
    base = f"http://127.0.0.1:{unused_tcp_port}/miniapp/admin"
    try:
        await processor.process(MessageUpdate(1, 42, 42, text="/start"))
        async with aiohttp.ClientSession() as client:
            owner = authorization(42)
            payload = {"username": "@New_User"}
            url = base + "/invites"
            async with client.post(url, headers=authorization(55), json=payload) as res:
                assert res.status == 403
            async with client.post(url, headers=owner, json={"username": "@@"}) as res:
                assert res.status == 400
            async with client.post(url, headers=owner, json=payload) as res:
                assert res.status == 200
                assert res.headers["Cache-Control"] == "no-store"
                command = (await res.json())["command"]
            for i, name in enumerate(("wrong", None, "new_USER", "new_user"), 2):
                await processor.process(MessageUpdate(i, i, i, username=name, text=command))
                async with client.get(base + "/settings", headers=authorization(i)) as res:
                    assert res.status == (200 if i == 4 else 403)
            async with client.get(base + "/users?admins=1&q=@new_user", headers=owner) as res:
                assert [u["user_id"] for u in (await res.json())["users"]] == [4]
            async with client.delete(base + "/users/4", headers=owner) as res:
                assert res.status == 200
            async with client.get(base + "/settings", headers=authorization(4)) as res:
                assert res.status == 403
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await app.close()


@pytest.mark.parametrize("backend", ["memory", "postgres"])
async def test_member_access_and_promotion_are_separate(
    backend, pg_url, pg_session_factory, unused_tcp_port, monkeypatch
):
    app = build_application(
        settings(
            owner_ids={42},
            bot_token=TOKEN,
            miniapp_port=unused_tcp_port,
            miniapp_url=APP_URL,
            journal_store=backend,
            database_url=pg_url,
        )
    )
    processor = app.pipeline.processor
    task = await start_ready(app, monkeypatch)
    base = f"http://127.0.0.1:{unused_tcp_port}/miniapp"
    try:
        await processor.process(MessageUpdate(1, 55, 55, text="/start", username="first"))
        async with aiohttp.ClientSession(base_url=base + "/") as client:
            owner, member = authorization(42), authorization(55)

            async def check(path, status, headers=member, method="GET", **kwargs):
                async with client.request(method, path, headers=headers, **kwargs) as res:
                    assert res.status == status
                    return await res.json() if status == 200 else None

            await check("mandates/active", 403)
            await check("admin/members/55", 200, owner, "PUT")
            await check("mandates/active", 200)
            await check("admin/settings", 403)
            await check("admin/users", 403)
            await check("admin/members", 403)
            await check("admin/users/55", 403, member, "PUT")
            await check("admin/members/66", 403, member, "PUT")
            await check("admin/members/42", 403, owner, "DELETE")
            await processor.process(CallbackUpdate(2, "2", 55, 55, None, "personal:settings"))
            settings_card = app.updates.sent[-1]
            [row] = settings_card.reply_markup.buttons
            [open_app] = row
            assert open_app.text == "Открыть Envoy"
            assert open_app.web_app_url == APP_URL
            await check("admin/users/55", 200, owner, "PUT")
            await check("admin/settings", 200)
            await check("admin/users/55", 200, owner, "DELETE")
            await check("admin/settings", 403)
            await check("mandates/active", 200)
            await check("admin/members/55", 200, owner, "DELETE")
            await check("mandates/active", 403)
            invite = await check(
                "admin/member-invites", 200, owner, "POST", json={"username": "next_user"}
            )
            cmd = invite["command"]
            await processor.process(MessageUpdate(3, 66, 66, text=cmd, username="next_user"))
            await check("mandates/active", 200, authorization(66))
            await check("admin/settings", 403, authorization(66))
            members = await check("admin/members?granted=1", 200, owner)
            assert [u["user_id"] for u in members["users"]] == [66]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await app.close()
