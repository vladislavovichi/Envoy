import asyncio
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import aiohttp

from envoy.app.meeting_bookings import InMemoryMeetingBookings
from envoy.app.meeting_preferences import InMemoryMeetingPreferences
from envoy.app.miniapp import OwnerApi, b64, sign_init_data, unb64
from envoy.app.owner_signing import InMemoryOwnerSigningStore
from envoy.app.personal_calendar import CalendarSync, InMemoryCalendarLinks, YandexCalendar
from envoy.app.personal_plan import InMemorySubscriptions, PersonalAccess
from envoy.crypto.aead import ContentCipher
from envoy.crypto.keys import SigningKey
from envoy.domain.ids import AgentId, SessionId, owner_for_user
from envoy.mandate.ports import InMemoryMandateStore
from envoy.persistence.admin_invites import PgAdminInvites
from envoy.persistence.calendar_links import PgCalendarLinks
from envoy.persistence.meeting_preferences import PgMeetingPreferences
from envoy.persistence.models import AdminInviteRow, CalendarLinkRow
from envoy.persistence.subscriptions import PgSubscriptions
from envoy.ports.clock import FixedClock
from envoy.ports.ids import SequentialIdGenerator
from envoy.ports.rng import SeededRng
from tests.support.mandates import meeting_data, meeting_mandate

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
    bookings = InMemoryMeetingBookings()
    reserved = NOW + timedelta(hours=1), NOW + timedelta(hours=2)
    assert await bookings.reserve(owner_for_user(2), SessionId(UUID(int=20)), reserved)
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
        calendar_links=CalendarSync(links, mandates, access.clock),
        meeting_bookings=bookings,
    )
    mocker.patch.object(
        YandexCalendar,
        "_report",
        return_value=(200, "BEGIN:VCALENDAR\nBEGIN:VFREEBUSY\nEND:VFREEBUSY\nEND:VCALENDAR"),
    )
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
        async with client.post(path + "/sync", headers=headers(1)) as response:
            assert response.status == 409
        async with client.post(path + "/sync", headers=headers(2)) as response:
            assert await response.json() == {
                "connected": True,
                "checked_at": NOW.isoformat(),
                "checked_from": NOW.isoformat(),
                "checked_until": (NOW + timedelta(days=7)).isoformat(),
                "blocked_slots": 0,
                "busy_intervals": [],
                "reserved_intervals": [[reserved[0].isoformat(), reserved[1].isoformat()]],
                "complete": True,
            }
        async with client.get(path, headers=headers(2)) as response:
            assert await response.json() == {
                "connected": True,
                "checked_at": NOW.isoformat(),
                "checked_from": NOW.isoformat(),
                "checked_until": (NOW + timedelta(days=7)).isoformat(),
                "blocked_slots": 0,
                "busy_intervals": [],
                "reserved_intervals": [[reserved[0].isoformat(), reserved[1].isoformat()]],
                "complete": True,
            }
        async with client.patch(path, headers=headers(2), json={"enabled": False}) as response:
            assert await response.json() == {"connected": False, "configured": True}
        assert await links.get(owner_for_user(2)) is None
        assert await links.configured(owner_for_user(2))
        async with client.get(path, headers=headers(2)) as response:
            assert await response.json() == {"connected": False, "configured": True}
        async with client.post(path + "/sync", headers=headers(2)) as response:
            assert response.status == 409
        async with client.patch(path, headers=headers(2), json={"enabled": True}) as response:
            assert await response.json() == {"connected": True, "configured": True}
        assert await links.get(owner_for_user(2)) == CALENDAR
        async with client.delete(path, headers=headers(2)) as response:
            assert await response.json() == {"connected": False}
    assert await links.get(owner_for_user(2)) is None


async def test_grafana_login_verifies_admin_access_and_consumes_tickets_once(
    aiohttp_server,
) -> None:
    clock = FixedClock(NOW)
    access = PersonalAccess(InMemorySubscriptions(), frozenset({1}), clock)
    await access.admin_invites.remember(2, "Admin", None)
    await access.admin_invites.set_access(2, True, role="admin")
    mandates = InMemoryMandateStore(SequentialIdGenerator())
    dashboard = "https://monitor.example.org/d/envoy?orgId=1#logs"
    api = OwnerApi(
        InMemoryOwnerSigningStore(mandates),
        mandates,
        clock,
        SeededRng(4),
        TOKEN,
        access.admins,
        agent_key=b"agent",
        agent_id=AgentId(UUID(int=9)),
        bot_id=501,
        access=access,
        grafana_url=dashboard,
        grafana_auth_proxy=True,
    )
    base = await aiohttp_server(api.app()) + "/miniapp/admin/grafana"
    async with aiohttp.ClientSession() as client:

        async def issue(user_id: int) -> dict[str, str]:
            async with client.post(base + "/login", headers=headers(user_id)) as response:
                assert response.status == 200
                assert response.headers["Cache-Control"] == "no-store"
                url = urlsplit((await response.json())["url"])
                assert (url.scheme, url.netloc, url.path, url.fragment) == (
                    "https",
                    "monitor.example.org",
                    "/envoy-login",
                    "",
                )
                return {"X-Envoy-Grafana-Ticket": parse_qs(url.query)["ticket"][0]}

        async def redeem(ticket: dict[str, str]) -> tuple[int, str | None]:
            async with client.get(base + "/redeem", headers=ticket) as response:
                if response.status == 204:
                    assert response.headers["X-Envoy-Grafana-Dashboard"] == dashboard
                return response.status, response.headers.get("X-Webauth-User")

        async with client.post(base + "/login") as response:
            assert response.status == 401
        async with client.post(base + "/login", headers=headers(3)) as response:
            assert response.status == 403
        assert await redeem({"X-Webauth-User": "admin"}) == (401, None)

        ticket = await issue(1)
        async with client.head(base + "/redeem", headers=ticket) as response:
            assert response.status == 405
        results = await asyncio.gather(redeem(ticket), redeem(ticket))
        assert (204, "envoy-telegram-1") in results
        assert (401, None) in results

        revoked_ticket = await issue(2)
        await access.admin_invites.set_access(2, False, role="admin")
        assert await redeem(revoked_ticket) == (403, None)

        expired_ticket = await issue(1)
        clock.advance(timedelta(minutes=1))
        assert await redeem(expired_ticket) == (401, None)


async def test_subscriber_can_sign_a_mandate_in_miniapp(aiohttp_server) -> None:
    subscriptions = InMemorySubscriptions()
    clock = FixedClock(NOW)
    access = PersonalAccess(subscriptions, frozenset({1}), clock)
    mandates = InMemoryMandateStore(SequentialIdGenerator())
    api = OwnerApi(
        InMemoryOwnerSigningStore(mandates),
        mandates,
        clock,
        SeededRng(4),
        TOKEN,
        access.admins,
        agent_key=b"agent",
        agent_id=AgentId(UUID(int=9)),
        bot_id=501,
        access=access,
    )
    server = await aiohttp_server(api.app())
    active = server + "/miniapp/mandates/active"
    challenges = server + "/miniapp/challenges"
    subscription = server + "/miniapp/profile/subscription"
    key = SigningKey.generate()
    async with aiohttp.ClientSession() as client:
        async with client.get(active, headers=headers(2)) as response:
            assert response.status == 403
        async with client.post(subscription) as response:
            assert response.status == 401
        async with client.get(subscription, headers=headers(2)) as response:
            assert response.status == 200
            assert await response.json() == {
                "included": False,
                "active": False,
                "expires_at": None,
                "price": 199,
            }
        for _ in range(2):
            async with client.post(subscription, headers=headers(2)) as response:
                assert response.status == 200
                assert response.headers["Cache-Control"] == "no-store"
                state = await response.json()
                assert state["active"]
                assert state["expires_at"] == "2027-01-31T12:00:00+00:00"
        async with client.get(subscription, headers=headers(1)) as response:
            assert await response.json() == {"included": True}
        await subscriptions.pay(3, NOW)
        for purpose, params in (
            ("enroll", {"public_key": b64(key.public().to_bytes())}),
            ("mandate", {"body": meeting_data()}),
        ):
            async with client.post(
                challenges, headers=headers(2), json={"purpose": purpose, "params": params}
            ) as response:
                assert response.status == 200
                challenge = await response.json()
            signature = b64(key.sign(unb64(challenge["bytes_to_sign"])))
            path = f"{challenges}/{challenge['id']}/signature"
            async with client.post(
                path, headers=headers(3), json={"signature": signature}
            ) as response:
                assert response.status == 409
            async with client.post(
                path, headers=headers(2), json={"signature": signature}
            ) as response:
                assert response.status == 200
        async with client.get(active, headers=headers(2)) as response:
            assert (await response.json())["mandate"]["attestation"] == "owner"
        async with client.get(active, headers=headers(3)) as response:
            assert (await response.json())["mandate"] is None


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
    assert await store.set_enabled(owner, False)
    restarted = PgCalendarLinks(pg_session_factory, cipher, key)
    assert await restarted.get(owner) is None
    assert await restarted.configured(owner)
    assert owner not in await restarted.owners()
    assert await restarted.set_enabled(owner, True)
    assert await restarted.get(owner) == CALENDAR
    await store.set(owner, None)
    assert await store.get(owner) is None
    assert not await store.configured(owner)


async def test_admin_invite_persists_and_grants_exactly_one_admin(pg_session_factory) -> None:
    store = PgAdminInvites(pg_session_factory)
    clock = FixedClock(NOW)
    subscriptions = PgSubscriptions(pg_session_factory)
    access = PersonalAccess(subscriptions, frozenset({1}), clock, store)
    code = await access.issue_admin_invite(1)
    assert code is not None
    async with pg_session_factory() as session:
        row = await session.get_one(AdminInviteRow, sha256(code.encode()).digest())
        assert row.expires_at == NOW + timedelta(days=1)

    restarted = PersonalAccess(
        subscriptions, frozenset({1}), clock, PgAdminInvites(pg_session_factory)
    )
    accepted = await asyncio.gather(
        restarted.redeem_admin_invite(2, code), restarted.redeem_admin_invite(3, code)
    )
    assert sum(accepted) == 1
    winner = 2 if accepted[0] else 3
    assert await access.is_admin(winner)
    assert await access.allows(winner)
    assert not await access.redeem_admin_invite(4, code)


async def test_admin_directory_and_revocation_survive_restart(pg_session_factory) -> None:
    store = PgAdminInvites(pg_session_factory)
    await store.remember(2, "Анна", "anna")
    await store.remember(2, "Аня", "anna_new")
    await store.remember(3, "Борис", None)
    assert await store.set_access(2, True, role="admin")
    access = PersonalAccess(
        PgSubscriptions(pg_session_factory), frozenset({1}), FixedClock(NOW), store
    )
    invitation = await access.issue_admin_invite(2)
    assert invitation
    reopened = PgAdminInvites(pg_session_factory)
    assert await reopened.has_admin(2)
    admins = await reopened.users(True, "anna", frozenset({1}), 0)
    assert [(u.user_id, u.name, u.username) for u in admins] == [(2, "Аня", "anna_new")]
    assert not await reopened.set_access(99, True, role="admin")
    assert await reopened.set_access(2, False, role="admin")
    assert not await access.is_admin(2)
    assert not await access.redeem_admin_invite(3, invitation)
    assert [u.user_id for u in await store.users(False, "", frozenset(), 2)] == [3]


async def test_reset_invites_from_all_issuers(pg_session_factory):
    store = PgAdminInvites(pg_session_factory)
    await store.issue(b"a" * 32, NOW + timedelta(days=1), 1)
    await store.issue(b"b" * 32, NOW + timedelta(days=1), 2)
    await store.reset_invites()
    assert not await store.redeem(b"a" * 32, 3, NOW)
    assert not await store.redeem(b"b" * 32, 4, NOW)


async def test_directory_can_grant_and_revoke_after_partial_restore(pg_session_factory):
    from envoy.persistence.models import BusinessConnectionRow, PersonalAdminRow, SubscriptionRow

    store = PgAdminInvites(pg_session_factory)
    async with pg_session_factory.begin() as session:
        session.add(PersonalAdminRow(user_id=55))
        session.add(SubscriptionRow(user_id=56, balance=0))
        for key, owner in (("one", 57), ("two", 57), ("three", 56)):
            session.add(
                BusinessConnectionRow(
                    id=key, owner_user_id=owner, user_chat_id=owner, rights={}, enabled=True
                )
            )
    assert [u.user_id for u in await store.users(True, "", frozenset(), 0)] == [55]
    assert [u.user_id for u in await store.users(False, "", frozenset(), 0)] == [56, 57]
    assert [u.user_id for u in await store.users(False, "57", frozenset(), 56)] == [57]
    assert not await store.users(False, "", frozenset({56, 57}), 0)
    assert await store.set_access(55, False, role="admin")
    assert not await store.has_admin(55)
    assert await store.set_access(57, True, role="admin")
    assert await store.has_admin(57)
    assert [u.user_id for u in await store.users(False, "", frozenset(), 0)] == [55, 56]
    assert not await store.set_access(999, True, role="admin")


async def test_meeting_preferences_follow_the_account_and_preserve_signed_terms(
    aiohttp_server,
) -> None:
    subscriptions = InMemorySubscriptions()
    clock = FixedClock(NOW)
    access = PersonalAccess(subscriptions, frozenset({1}), clock)
    mandates = InMemoryMandateStore(SequentialIdGenerator(), clock)
    api = OwnerApi(
        InMemoryOwnerSigningStore(mandates),
        mandates,
        clock,
        SeededRng(4),
        TOKEN,
        access.admins,
        agent_key=b"agent",
        agent_id=AgentId(UUID(int=9)),
        bot_id=501,
        access=access,
        meeting_preferences=InMemoryMeetingPreferences(),
    )
    owner = owner_for_user(2)
    stored = await mandates.save_draft(
        owner, meeting_mandate(escalation={"always": []}, keep_across_weeks=True), b"salt"
    )
    await mandates.activate_signed(owner, stored.id, None, b"signature")
    path = (await aiohttp_server(api.app())) + "/miniapp/meeting-preferences"

    async with aiohttp.ClientSession() as client:
        async with client.get(path) as response:
            assert response.status == 401
        async with client.patch(
            path, headers=headers(2), json={"private_calendar": True}
        ) as response:
            assert response.status == 403
        await subscriptions.pay(2, NOW)
        async with client.get(path, headers=headers(2)) as response:
            assert response.status == 200
            assert response.headers["Cache-Control"] == "no-store"
            assert await response.json() == {
                "auto_meeting_title": False,
                "confirm_before_agreeing": False,
                "private_calendar": False,
                "keep_across_weeks": True,
                "default_duration_minutes": 30,
                "minimum_duration_minutes": 15,
                "confirmation_timeout_minutes": 2880,
            }
        for invalid in [
            {"private_calendar": "false"},
            {"private_calendar": 1},
            {"auto_meeting_title": 1},
            {"owner_id": 1},
            {"default_duration_minutes": 0},
            {"default_duration_minutes": 721},
            {"default_duration_minutes": "45"},
            {"minimum_duration_minutes": 31},
            {"minimum_duration_minutes": 0},
            {"confirmation_timeout_minutes": 0},
            {"confirmation_timeout_minutes": 10081},
            {"confirmation_timeout_minutes": "60"},
        ]:
            async with client.patch(path, headers=headers(2), json=invalid) as response:
                assert response.status == 400
        async with client.patch(
            path,
            headers=headers(2),
            json={
                "keep_across_weeks": False,
                "default_duration_minutes": 45,
                "minimum_duration_minutes": 30,
                "confirmation_timeout_minutes": 60,
                "auto_meeting_title": True,
            },
        ) as response:
            assert response.status == 200
            assert (await response.json())["keep_across_weeks"] is False
        async with client.patch(
            path, headers=headers(2), json={"private_calendar": True}
        ) as response:
            assert response.status == 200
        async with client.get(path, headers=headers(1)) as response:
            assert await response.json() == {
                "auto_meeting_title": False,
                "confirm_before_agreeing": True,
                "private_calendar": False,
                "keep_across_weeks": False,
                "default_duration_minutes": 30,
                "minimum_duration_minutes": 15,
                "confirmation_timeout_minutes": 2880,
            }

    async with (
        aiohttp.ClientSession() as reopened,
        reopened.get(path, headers=headers(2)) as response,
    ):
        assert await response.json() == {
            "auto_meeting_title": True,
            "confirm_before_agreeing": False,
            "private_calendar": True,
            "keep_across_weeks": False,
            "default_duration_minutes": 45,
            "minimum_duration_minutes": 30,
            "confirmation_timeout_minutes": 60,
        }
    active = await mandates.active(owner)
    assert active is not None
    assert active.id == stored.id
    assert active.mandate.keep_across_weeks is True
    assert active.mandate.privacy is None


async def test_postgres_meeting_preferences_persist_and_merge_concurrent_changes(
    pg_session_factory,
) -> None:
    owner = owner_for_user(2)
    store = PgMeetingPreferences(pg_session_factory)
    await asyncio.gather(
        store.update(owner, {"private_calendar": True}),
        store.update(owner, {"confirm_before_agreeing": False}),
    )
    reopened = PgMeetingPreferences(pg_session_factory)
    assert await reopened.get(owner) == {
        "private_calendar": True,
        "confirm_before_agreeing": False,
    }
    assert await reopened.get(owner_for_user(1)) == {}
