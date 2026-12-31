import pytest

from envoy.domain.telegram import PaymentUpdate
from envoy.telegram.mapping import map_update


@pytest.mark.parametrize("payment_key", ["successful_payment", "refunded_payment"])
def test_map_update_rejects_usd_payment(payment_key: str) -> None:
    raw = {
        "update_id": 1,
        "message": {
            "chat": {"id": 42, "type": "private"},
            payment_key: {
                "invoice_payload": "payload",
                "telegram_payment_charge_id": "charge",
                "total_amount": 100,
                "currency": "USD",
            },
        },
    }

    assert not isinstance(map_update(raw), PaymentUpdate)


def test_map_update_accepts_xtr_payment() -> None:
    raw = {
        "update_id": 1,
        "message": {
            "chat": {"id": 42, "type": "private"},
            "successful_payment": {
                "invoice_payload": "payload",
                "telegram_payment_charge_id": "charge",
                "total_amount": 1,
                "currency": "XTR",
            },
        },
    }

    assert isinstance(map_update(raw), PaymentUpdate)
