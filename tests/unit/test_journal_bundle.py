from dataclasses import replace
from uuid import UUID

import pytest

from envoy.crypto.aead import ContentCipher
from envoy.crypto.keys import SigningKey
from envoy.domain.events import DepositChanged, Disclosed, PeerMessage
from envoy.domain.ids import AgentId, SessionId
from envoy.journal.bundle import (
    InvalidBundle,
    build_bundle,
    decode_bundle,
    encode_bundle,
    join_parts,
    split_parts,
    verify_bundle,
)
from envoy.journal.chain import JournalAuthor
from envoy.journal.memory import InMemoryJournalStore, InMemoryKeyVault
from envoy.ports.clock import FixedClock
from envoy.ports.rng import SeededRng
from envoy.protocol.envelope import WIRE_VERSION, Envelope, encode_message
from tests.support.sessions import T0

SID = SessionId(UUID("01936d1c-7b5a-7c3e-8f00-0000000000b1"))
MINE = SigningKey.from_bytes(b"\x01" * 32)
THEIRS = SigningKey.from_bytes(b"\x02" * 32)
AGENT = AgentId(UUID(int=5))
COMMITMENT = b"c" * 32
OFFER = b"o" * 32
SECRET_PAYER = 987654321


def message(signer: SigningKey, kind: str, seq: int, body: dict, sid: SessionId = SID) -> str:
    stamp = int(T0.timestamp())
    return encode_message(
        Envelope(
            v=WIRE_VERSION,
            sid=sid,
            seq=seq,
            ack=0,
            type=kind,
            body=body,
            ts=stamp,
            exp=stamp + 600,
            nonce=seq.to_bytes(16, "big"),
        ),
        signer,
    )


SENT = message(MINE, "accept", 1, {"offer_hash": OFFER})
RECEIVED = message(THEIRS, "commit", 2, {"stage": "ready", "offer_hash": OFFER})


async def journal(events: list) -> tuple:
    vault = InMemoryKeyVault()
    store = InMemoryJournalStore(vault)
    cipher = ContentCipher(SeededRng(1))
    author = JournalAuthor(SID, AGENT, MINE, store, store, vault, cipher, FixedClock(T0))
    for event in events:
        from envoy.domain.events import encode_event

        kind, payload = encode_event(event)
        await author.record(kind, payload, COMMITMENT)
    return await store.read(SID), vault, cipher


def standard_events() -> list:
    return [
        Disclosed(),
        PeerMessage(direction="out", text=SENT),
        DepositChanged(payer=SECRET_PAYER, state="HELD", amount=50),
        PeerMessage(direction="in", text=RECEIVED),
    ]


async def bundle(events: list | None = None):
    entries, vault, cipher = await journal(events or standard_events())
    return await build_bundle(SID, entries, vault, cipher)


def check(item, sent=(SENT,), received=(RECEIVED,)):
    return verify_bundle(
        item,
        sid=SID,
        author_key=MINE.public(),
        reader_key=THEIRS.public(),
        expected_from_author=sent,
        expected_from_reader=received,
    )


async def test_an_honest_bundle_is_verified() -> None:
    report = check(await bundle())
    assert report.verified
    assert report.chain_ok
    assert report.signatures_ok
    assert report.agreed_offer == OFFER
    assert report.problems == ()


async def test_only_protocol_messages_are_disclosed() -> None:
    item = await bundle()
    disclosed = [entry.type.value for entry in item.entries if entry.key is not None]
    assert disclosed == ["peer_message", "peer_message"]
    assert [entry.payload_ciphertext for entry in item.entries if entry.key is None] == [None] * 2
    assert str(SECRET_PAYER).encode() not in encode_bundle(item)


async def test_a_round_trip_through_parts_keeps_the_bundle() -> None:
    item = await bundle()
    data = encode_bundle(item)
    parts = split_parts(data, 100)
    assert len(parts) > 1
    assert decode_bundle(join_parts(parts)) == item


@pytest.mark.parametrize("change", ["payload", "reorder", "remove", "timestamp"])
async def test_editing_history_breaks_the_chain(change: str) -> None:
    item = await bundle()
    entries = list(item.entries)
    if change == "payload":
        entries[1] = replace(entries[1], payload_hash=b"x" * 32)
    elif change == "reorder":
        entries[1], entries[2] = entries[2], entries[1]
    elif change == "remove":
        del entries[1]
    else:
        entries[2] = replace(entries[2], ts=T0.replace(year=2030))
    report = check(replace(item, entries=tuple(entries)))
    assert not report.chain_ok
    assert not report.verified


async def test_a_swapped_disclosure_is_detected() -> None:
    item = await bundle()
    entries = list(item.entries)
    entries[1] = replace(entries[1], key=b"k" * 32)
    report = check(replace(item, entries=tuple(entries)))
    assert not report.verified


async def test_a_foreign_author_signature_is_detected() -> None:
    report = verify_bundle(
        await bundle(),
        sid=SID,
        author_key=THEIRS.public(),
        reader_key=THEIRS.public(),
        expected_from_author=(SENT,),
        expected_from_reader=(RECEIVED,),
    )
    assert not report.verified


async def test_a_forged_counterpart_message_is_detected() -> None:
    forged = message(MINE, "commit", 2, {"stage": "ready", "offer_hash": OFFER})
    item = await bundle(
        [PeerMessage(direction="out", text=SENT), PeerMessage(direction="in", text=forged)]
    )
    report = check(item, received=())
    assert not report.signatures_ok


async def test_a_message_from_another_session_is_detected() -> None:
    other = message(MINE, "accept", 1, {"offer_hash": OFFER}, SessionId(UUID(int=1, version=7)))
    report = check(await bundle([PeerMessage(direction="out", text=other)]), sent=(), received=())
    assert not report.signatures_ok


async def test_a_truncated_tail_is_found_through_the_other_side() -> None:
    item = await bundle()
    report = check(replace(item, entries=item.entries[:2]))
    assert report.chain_ok
    assert not report.verified
    assert "missing_messages" in report.problems


async def test_a_bundle_without_counterpart_messages_is_unverified() -> None:
    report = check(await bundle([PeerMessage(direction="out", text=SENT)]), received=())
    assert not report.verified
    assert "no_counterpart_messages" in report.problems


async def test_another_session_bundle_is_unverified() -> None:
    item = await bundle()
    report = verify_bundle(
        item,
        sid=SessionId(UUID(int=2)),
        author_key=MINE.public(),
        reader_key=THEIRS.public(),
        expected_from_author=(),
        expected_from_reader=(),
    )
    assert "wrong_session" in report.problems


@pytest.mark.parametrize("data", [b"", b"junk", b"x" * 50])
def test_garbage_is_not_a_bundle(data: bytes) -> None:
    with pytest.raises(InvalidBundle):
        decode_bundle(data)


def test_a_decompression_bomb_is_refused() -> None:
    import zlib

    with pytest.raises(InvalidBundle):
        decode_bundle(zlib.compress(b"\x00" * 5_000_000, 9))
