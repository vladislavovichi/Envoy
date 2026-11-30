import secrets
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol

from envoy.app.admin_invites import AccessRole, AdminInvites, InMemoryAdminInvites, invite_digest
from envoy.ports.clock import Clock

SUBSCRIPTION_PRICE = 199


@dataclass(frozen=True)
class PersonalPlan:
    active_meetings: int


class PersonalPlans(Protocol):
    async def for_user(self, user_id: int) -> PersonalPlan: ...


class FreePersonalPlans:
    async def for_user(self, user_id: int) -> PersonalPlan:
        return PersonalPlan(active_meetings=1)


@dataclass(frozen=True)
class Subscription:
    expires_at: datetime | None = None
    balance: int = 0

    def active(self, now: datetime) -> bool:
        return self.expires_at is not None and self.expires_at > now

    def pay(self, now: datetime) -> Subscription:
        if self.active(now):
            return self
        year, month = divmod(now.year * 12 + now.month, 12)
        month += 1
        day = min(now.day, monthrange(year, month)[1])
        balance = self.balance + SUBSCRIPTION_PRICE
        return Subscription(
            now.replace(year=year, month=month, day=day), balance - SUBSCRIPTION_PRICE
        )


class Subscriptions(Protocol):
    async def get(self, user_id: int) -> Subscription: ...
    async def pay(self, user_id: int, now: datetime) -> Subscription: ...


class InMemorySubscriptions:
    def __init__(self) -> None:
        self._subscriptions: dict[int, Subscription] = {}

    async def get(self, user_id: int) -> Subscription:
        return self._subscriptions.get(user_id, Subscription())

    async def pay(self, user_id: int, now: datetime) -> Subscription:
        subscription = (await self.get(user_id)).pay(now)
        self._subscriptions[user_id] = subscription
        return subscription


@dataclass(frozen=True)
class PersonalAccess:
    subscriptions: Subscriptions
    admins: frozenset[int]
    clock: Clock
    admin_invites: AdminInvites = field(default_factory=InMemoryAdminInvites)

    async def is_admin(self, user_id: int) -> bool:
        return user_id in self.admins or await self.admin_invites.has_admin(user_id)

    async def allows(self, user_id: int) -> bool:
        return (
            await self.is_admin(user_id)
            or await self.admin_invites.has_app_access(user_id)
            or (await self.subscriptions.get(user_id)).active(self.clock.now())
        )

    async def issue_admin_invite(
        self, user_id: int, username: str | None = None, *, role: AccessRole = "admin"
    ) -> str | None:
        if not await self.is_admin(user_id):
            return None
        if role == "user" and not username:
            return None
        prefix = "userTo_" if role == "user" else ("adminTo_" if username else "admin_")
        code = prefix + secrets.token_urlsafe(24)
        await self.admin_invites.issue(
            invite_digest(code, username), self.clock.now() + timedelta(days=1), user_id
        )
        return code

    async def redeem_admin_invite(
        self, user_id: int, code: str, username: str | None = None
    ) -> bool:
        if user_id in self.admins:
            return False
        return await self.admin_invites.redeem(
            invite_digest(code, username),
            user_id,
            self.clock.now(),
            role="user" if code.startswith("userTo_") else "admin",
        )
