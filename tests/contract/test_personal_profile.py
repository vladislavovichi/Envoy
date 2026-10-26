import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID

import aiohttp

from envoy.app.miniapp import OwnerApi, sign_init_data
from envoy.app.owner_signing import InMemoryOwnerSigningStore
from envoy.app.personal_calendar import InMemoryCalendarLinks, YandexCalendar
from envoy.app.personal_plan import InMemorySubscriptions, PersonalAccess
from envoy.crypto.aead import ContentCipher
from envoy.domain.ids import AgentId, owner_for_user
from envoy.mandate.ports import InMemoryMandateStore
from envoy.persistence.calendar_links import PgCalendarLinks
from envoy.persistence.models import CalendarLinkRow
from envoy.persistence.subscriptions import PgSubscriptions
from envoy.ports.clock import FixedClock
from envoy.ports.ids import SequentialIdGenerator
from envoy.ports.rng import SeededRng

NOW = datetime(2026, 12, 31, 12, tzinfo=UTC)
TOKEN = "test:token"
CALENDAR = YandexCalendar(
    "https://caldav.yandex.ru/calendars/user%40yandex.ru/events-default/",
    "user@yandex.ru",
    "app-password",
)


def headers(user_id: int) -> dict[str, str]:
    init = sign_init_data(
        {"auth_date": str(int(NOW.timestamp())), "user": f'{{"id": {user_id}}}'}, TOKEN
    )
    return {"Authorization": f"tma {init}"}


async def test_calendar_api_is_private_and_requires_a_subscription(aiohttp_server, mocker) -> None:
    subscriptions = InMemorySubscriptions()
    access = PersonalAccess(subscriptions, frozenset({1}), FixedClock(NOW))
    links = InMemoryCalendarLinks()
    mandates = InMemoryMandateStore(SequentialIdGenerator())
    api = OwnerApi(
        InMemoryOwnerSigningStore(mandates),
        mandates,
        access.clock,
        SeededRng(4),
        TOKEN,
        access.admins,
        agent_key=b"agent",
        agent_id=AgentId(UUID(int=9)),
        bot_id=501,
        access=access,
        calendar_links=links,
    )
    mocker.patch.object(YandexCalendar, "busy", return_value=frozenset())
    server = await aiohttp_server(api.app())
    path = server + "/miniapp/profile/calendar"
    async with aiohttp.ClientSession() as client:
        async with client.get(path) as response:
            assert response.status == 401
        async with client.get(path, headers=headers(2)) as response:
            assert response.status == 403
        await subscriptions.pay(2, NOW)
        async with client.put(
            path,
            headers=headers(2),
            json={"url": CALENDAR.url, "login": CALENDAR.login, "password": CALENDAR.password},
        ) as response:
            assert response.status == 200
            assert await response.json() == {"connected": True}
        async with client.get(path, headers=headers(1)) as response:
            assert await response.json() == {"connected": False}
        async with client.delete(path, headers=headers(2)) as response:
            assert await response.json() == {"connected": False}
    assert await links.get(owner_for_user(2)) is None


async def test_personal_profile_persists_and_demo_payment_is_atomic(pg_session_factory) -> None:
    subscriptions = PgSubscriptions(pg_session_factory)
    first, duplicate = await asyncio.gather(subscriptions.pay(2, NOW), subscriptions.pay(2, NOW))
    assert first == duplicate
    assert first.expires_at == datetime(2027, 1, 31, 12, tzinfo=UTC)
    assert first.balance == 0
    assert await PgSubscriptions(pg_session_factory).get(2) == first
    renewal = await subscriptions.pay(2, NOW + timedelta(days=31))
    assert renewal.expires_at == datetime(2027, 2, 28, 12, tzinfo=UTC)

    cipher = ContentCipher(SeededRng(3))
    key = cipher.generate_key()
    store = PgCalendarLinks(pg_session_factory, cipher, key)
    owner = owner_for_user(2)
    await store.set(owner, CALENDAR)
    async with pg_session_factory() as session:
        row = await session.get_one(CalendarLinkRow, owner)
        assert CALENDAR.password.encode() not in row.credentials
    assert await PgCalendarLinks(pg_session_factory, cipher, key).get(owner) == CALENDAR
    assert await store.get(owner_for_user(3)) is None
    await store.set(owner, None)
    assert await store.get(owner) is None
