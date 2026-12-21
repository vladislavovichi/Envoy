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


async def test_charge_changes_require_the_expected_state(store) -> None:
    charge = StarsCharge("c1", 7, 50, "unsent")
    assert await store.charge("c1") is None
    assert await store.insert_charge(charge)
    assert not await store.insert_charge(replace(charge, payer=999))
    paid = replace(charge, state="paid", telegram_charge_id="tg-1")
    assert await store.replace_charge(charge, paid)
    assert not await store.replace_charge(charge, replace(paid, telegram_charge_id="wrong"))
    assert not await store.replace_charge(paid, replace(paid, payer=999, state="captured"))
    assert await store.charge("c1") == paid


async def test_gift_intent_is_claimed_only_once(store) -> None:
    intent = GiftIntent("k1", 8, "gift", 50, "sending", T0)
    assert await store.gift("k1") is None
    assert await store.insert_gift(intent)
    assert not await store.insert_gift(replace(intent, recipient=99))
    await store.finish_gift(intent.key, "sent")
    await store.finish_gift(intent.key, "failed")
    assert await store.gift("k1") == replace(intent, state="sent")


async def test_only_one_settlement_can_claim_a_paid_charge(store) -> None:
    import asyncio

    paid = StarsCharge("paid", 7, 50, "paid", "telegram-payment")
    assert await store.insert_charge(paid)
    results = await asyncio.gather(
        store.replace_charge(paid, replace(paid, state="captured")),
        store.replace_charge(paid, replace(paid, state="refunding")),
    )
    assert sum(results) == 1
    current = await store.charge(paid.id)
    assert current == replace(paid, state="captured" if results[0] else "refunding")


async def test_a_telegram_charge_id_can_only_bind_one_invoice(store) -> None:
    first = StarsCharge("first", 7, 50, "pending")
    second = StarsCharge("second", 7, 50, "pending")
    for charge in (first, second):
        assert await store.insert_charge(charge)
    assert await store.replace_charge(
        first, replace(first, state="paid", telegram_charge_id="same")
    )
    assert not await store.replace_charge(
        second, replace(second, state="paid", telegram_charge_id="same")
    )
    assert await store.charge(second.id) == second
