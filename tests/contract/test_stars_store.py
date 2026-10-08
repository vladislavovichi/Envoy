from dataclasses import replace

import pytest

from envoy.payments.stars import GiftIntent, InMemoryStarsStore, StarsCharge
from envoy.persistence.stars_repo import PgStarsStore
from tests.support.sessions import T0


@pytest.fixture(params=["memory", "postgres"])
def store(request):
    if request.param == "memory":
        return InMemoryStarsStore()
    return PgStarsStore(request.getfixturevalue("pg_session_factory"))


async def test_charges_are_upserted(store) -> None:
    charge = StarsCharge("c1", 7, 50, "unsent")
    assert await store.charge("c1") is None
    await store.save_charge(charge)
    paid = replace(charge, state="paid", telegram_charge_id="tg-1")
    await store.save_charge(paid)
    assert await store.charge("c1") == paid


async def test_gift_intents_are_upserted(store) -> None:
    intent = GiftIntent("k1", 8, "gift", 50, "sending", T0)
    assert await store.gift("k1") is None
    await store.save_gift(intent)
    await store.save_gift(replace(intent, state="sent"))
    assert await store.gift("k1") == replace(intent, state="sent")
