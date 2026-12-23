import asyncio
import json
from html import escape
from uuid import UUID

import pytest
from aiohttp import web

from envoy.app.bootstrap import build_application, default_registries
from envoy.app.settings import Settings
from envoy.domain.events import JournalEntryType
from envoy.domain.ids import SessionId
from envoy.domain.telegram import MessageUpdate, SentMessage, TextEntity
from envoy.ports.registry import UnknownImplementation
from envoy.telegram.memory import FakeTransport
from envoy.telegram.ports import MessageSender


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


@pytest.mark.parametrize("store_name", ["memory", "postgres"])
async def test_bootstrap_swaps_journal_store_by_config(
    store_name, pg_url, pg_session_factory
) -> None:
    app = build_application(settings(journal_store=store_name, database_url=pg_url))
    try:
        session = SessionId(UUID(int=1234567))
        entry = await app.record(session, JournalEntryType.session_opened, b"hello", b"commitment")
        entries = await app.reader.read(session)
        app.verifier.verify(entries, {entry.author: app.public_key})
        assert await app.verifier.read_payload(entry, app.vault, app.cipher) == b"hello"
    finally:
        await app.close()


@pytest.mark.parametrize("transport", ["fake", "aiogram"])
async def test_bootstrap_swaps_telegram_transport_by_config(transport, fake_bot_api) -> None:
    app = build_application(
        settings(
            telegram_transport=transport,
            bot_token="123456:TEST",
            telegram_api_base=fake_bot_api.base_url,
        )
    )
    try:
        assert (await app.sender.send_message(42, "hello")).text == "hello"
    finally:
        await app.close()


@pytest.mark.parametrize(
    ("url", "menu_rejected", "agent_protocol"),
    [
        ("https://new.example.org/app/", False, True),
        ("https://new.example.org/app/", True, False),
        (None, False, False),
    ],
)
async def test_bot_publishes_telegram_profile_at_startup(
    aiohttp_server, tmp_path, monkeypatch, url, menu_rejected, agent_protocol
) -> None:
    monkeypatch.chdir(tmp_path)
    if url is not None:
        (tmp_path / "envoy.toml").write_text(f'miniapp_url = "{url}"\n')
    if agent_protocol:
        description = "Бот для согласования встреч. ".ljust(512, "А")
        (tmp_path / "envoy.telegram.toml").write_text(
            f'description = "{description}"\n'
            'menu_text = "Условия"\n'
            '[commands]\nmenu = "Показать кабинет"\n',
            encoding="utf-8",
        )

    calls = {}
    polling = asyncio.Event()

    async def telegram(request):
        method = request.match_info["method"]
        calls[method] = await request.post()
        if method == "getUpdates":
            polling.set()
            return web.json_response({"ok": True, "result": []})
        if method == "sendRichMessage":
            result = {"message_id": 1, "chat": {"id": 42}, "rich_message": {"blocks": []}}
            return web.json_response({"ok": True, "result": result})
        if method == "setChatMenuButton" and menu_rejected:
            return web.json_response(
                {"ok": False, "error_code": 400, "description": "Invalid button"}, status=400
            )
        return web.json_response({"ok": True, "result": True})

    api = web.Application()
    api.router.add_post("/bot123456:TEST/{method}", telegram)
    app = build_application(
        settings(
            telegram_transport="aiogram",
            telegram_api_base=await aiohttp_server(api),
            bot_token="123456:TEST",
            owner_ids={42},
            agent_protocol=agent_protocol,
        )
    )
    task = asyncio.create_task(app.runtime.run())
    try:
        await asyncio.wait_for(polling.wait(), timeout=5)
        if url is None:
            assert "setChatMenuButton" not in calls
        else:
            button = json.loads(calls["setChatMenuButton"]["menu_button"])
            assert button["type"] == "web_app"
            assert button["web_app"]["url"] == url
            assert button["text"] == ("Условия" if agent_protocol else "Открыть Envoy")
        commands = calls["setMyCommands"]
        assert json.loads(commands["scope"]) == {"type": "all_private_chats"}
        hints = {item["command"]: item["description"] for item in json.loads(commands["commands"])}
        assert hints == {"start": "Начать работу с Envoy"}
        description = calls["setMyDescription"]["description"]
        assert description.startswith("Бот для согласования встреч" if agent_protocol else "Envoy")
        assert len(description) <= 512
        assert description.endswith(app.public_key.fingerprint()) is agent_protocol
        if url is not None:
            await app.pipeline.processor.process(MessageUpdate(1, 42, 42, text="/start"))
            message = calls["sendRichMessage"]
            html = json.loads(message["rich_message"])["html"]
            assert "<h3>Добро пожаловать в Envoy</h3>" in html
            assert (
                f'<tg-button type="web_app" url="{escape(url)}" style="primary">'
                "Открыть Envoy</tg-button>"
            ) in html
            assert "reply_markup" not in message
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await app.close()


async def test_unknown_implementation_name_fails_fast_with_known_list() -> None:
    with pytest.raises(UnknownImplementation, match="memory.*postgres"):
        build_application(settings(journal_store="missing"))


async def test_composition_root_wires_ports_with_autospec_mocks(mocker) -> None:
    sender = mocker.create_autospec(MessageSender, instance=True)
    sender.send_message.return_value = SentMessage(1, 42, "hello")
    registries = default_registries()
    registries.senders.register("custom", lambda **kwargs: sender)
    from envoy.telegram.ports import UpdateSource

    source = mocker.create_autospec(UpdateSource, instance=True)
    registries.sources.register("custom", lambda **kwargs: source)
    registries.surfaces.register("custom", lambda sender: FakeTransport())
    app = build_application(settings(telegram_transport="custom"), registries=registries)
    try:
        from envoy.app.owner_view import TextOwnerView

        assert isinstance(app.pipeline.owner_view, TextOwnerView)
        assert (await app.sender.send_message(42, "hello")).message_id == 1
        sender.send_message.assert_awaited_once_with(
            42,
            "hello",
            reply_markup=None,
            business_connection_id=None,
            thread_id=None,
            entities=(TextEntity("bold", 0, 5),),
        )
    finally:
        await app.close()


async def test_bootstrap_enables_owner_widgets_by_default() -> None:
    from envoy.widgets.owner_view import WidgetOwnerView

    app = build_application(settings())
    try:
        assert isinstance(app.pipeline.owner_view, WidgetOwnerView)
    finally:
        await app.close()
