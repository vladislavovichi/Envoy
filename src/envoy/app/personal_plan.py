from calendar import monthrange
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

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

    async def allows(self, user_id: int) -> bool:
        return user_id in self.admins or (await self.subscriptions.get(user_id)).active(
            self.clock.now()
        )
