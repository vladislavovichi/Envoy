import zlib
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from typing import Any
from uuid import UUID

from envoy.crypto.aead import ContentCipher
from envoy.crypto.keys import PublicKey
from envoy.domain.canonical import decode, encode
from envoy.domain.errors import ContentErased, DecryptionFailed
from envoy.domain.events import JournalEntryType, PeerMessage, decode_event
from envoy.domain.ids import AgentId, SessionId
from envoy.domain.journal import JournalEntry
from envoy.journal.hashing import associated_data
from envoy.journal.ports import KeyVault
from envoy.ports.rng import SystemRng
from envoy.protocol.envelope import InvalidEnvelope, decode_message

MAX_BUNDLE = 1_000_000
HASH_SIZE = 32


class InvalidBundle(ValueError):
    pass


@dataclass(frozen=True)
class BundleEntry:
    seq: int
    prev_hash: bytes
    type: JournalEntryType
    payload_hash: bytes
    author: AgentId
    ts: datetime
    mandate_commitment: bytes
    entry_hash: bytes
    signature: bytes
    payload_ciphertext: bytes | None = None
    key: bytes | None = None


@dataclass(frozen=True)
class JournalBundle:
    session_id: SessionId
    entries: tuple[BundleEntry, ...]


@dataclass(frozen=True)
class BundleReport:
    chain_ok: bool
    signatures_ok: bool
    agreed_offer: bytes | None
    disclosed: int
    withheld: int
    problems: tuple[str, ...]

    @property
    def verified(self) -> bool:
        return self.chain_ok and self.signatures_ok and not self.problems


async def build_bundle(
    sid: SessionId, entries: Sequence[JournalEntry], vault: KeyVault, cipher: ContentCipher
) -> JournalBundle:
    items = []
    for entry in entries:
        key = None
        if entry.type is JournalEntryType.peer_message:
            try:
                key = await vault.entry_key(entry.session_id, entry.seq)
            except ContentErased:
                key = None
        items.append(
            BundleEntry(
                seq=entry.seq,
                prev_hash=entry.prev_hash,
                type=entry.type,
                payload_hash=sha256(entry.payload_ciphertext).digest(),
                author=entry.author,
                ts=entry.ts,
                mandate_commitment=entry.mandate_commitment,
                entry_hash=entry.entry_hash,
                signature=entry.signature,
                payload_ciphertext=None if key is None else entry.payload_ciphertext,
                key=key,
            )
        )
    return JournalBundle(sid, tuple(items))


def encode_bundle(bundle: JournalBundle) -> bytes:
    rows = [
        [
            item.seq,
            item.prev_hash,
            item.type.value,
            item.payload_hash,
            item.author,
            item.ts,
            item.mandate_commitment,
            item.entry_hash,
            item.signature,
            item.payload_ciphertext,
            item.key,
        ]
        for item in bundle.entries
    ]
    return zlib.compress(encode([bundle.session_id, rows]), 9)


def _entry(row: Sequence[Any]) -> BundleEntry:
    seq, previous, kind, payload_hash, author, ts, commitment, digest, signature, body, key = row
    if not isinstance(seq, int) or not isinstance(ts, datetime) or not isinstance(author, UUID):
        raise InvalidBundle("entry fields have wrong types")
    return BundleEntry(
        seq,
        bytes(previous),
        JournalEntryType(kind),
        bytes(payload_hash),
        AgentId(author),
        ts,
        bytes(commitment),
        bytes(digest),
        bytes(signature),
        None if body is None else bytes(body),
        None if key is None else bytes(key),
    )


def decode_bundle(data: bytes) -> JournalBundle:
    try:
        inflater = zlib.decompressobj()
        raw = inflater.decompress(data, MAX_BUNDLE)
        if inflater.unconsumed_tail or not inflater.eof or inflater.unused_data:
            raise InvalidBundle("bundle is truncated or too large")
        sid, rows = decode(raw)
        if not isinstance(sid, UUID):
            raise InvalidBundle("session id is missing")
        return JournalBundle(SessionId(sid), tuple(_entry(row) for row in rows))
    except InvalidBundle:
        raise
    except Exception:
        raise InvalidBundle("bundle cannot be decoded") from None


def split_parts(data: bytes, size: int) -> tuple[bytes, ...]:
    return tuple(data[start : start + size] for start in range(0, len(data), size))


def join_parts(parts: Sequence[bytes]) -> bytes:
    return b"".join(parts)


def _recomputed(sid: SessionId, item: BundleEntry) -> bytes:
    return sha256(
        encode(
            [
                sid,
                item.prev_hash,
                item.seq,
                item.type.value,
                item.payload_hash,
                item.author,
                item.ts,
                item.mandate_commitment,
            ]
        )
    ).digest()


def _chain_ok(bundle: JournalBundle, author_key: PublicKey) -> bool:
    previous = b""
    for seq, item in enumerate(bundle.entries):
        if item.seq != seq or item.prev_hash != previous:
            return False
        if _recomputed(bundle.session_id, item) != item.entry_hash:
            return False
        if not author_key.verify(item.entry_hash, item.signature):
            return False
        previous = item.entry_hash
    return True


def _disclosed_message(
    sid: SessionId, item: BundleEntry, cipher: ContentCipher
) -> PeerMessage | None:
    if item.key is None or item.payload_ciphertext is None:
        return None
    if sha256(item.payload_ciphertext).digest() != item.payload_hash:
        return None
    try:
        payload = cipher.decrypt(item.key, item.payload_ciphertext, associated_data(sid, item.seq))
        event = decode_event(item.type, payload)
    except DecryptionFailed, ValueError:
        return None
    return event if isinstance(event, PeerMessage) else None


def verify_bundle(
    bundle: JournalBundle,
    *,
    sid: SessionId,
    author_key: PublicKey,
    reader_key: PublicKey,
    expected_from_author: Collection[str],
    expected_from_reader: Collection[str],
) -> BundleReport:
    cipher = ContentCipher(SystemRng())
    problems: list[str] = []
    if bundle.session_id != sid:
        problems.append("wrong_session")
    chain_ok = bool(bundle.entries) and _chain_ok(bundle, author_key)
    signatures_ok = True
    agreed: bytes | None = None
    from_author: set[str] = set()
    from_reader: set[str] = set()
    disclosed = withheld = 0
    for item in bundle.entries:
        if item.key is None:
            withheld += 1
            if item.type is JournalEntryType.peer_message:
                problems.append("erased_message")
            continue
        message = _disclosed_message(bundle.session_id, item, cipher)
        if message is None:
            signatures_ok = False
            continue
        disclosed += 1
        outgoing = message.direction == "out"
        try:
            decoded = decode_message(message.text)
        except InvalidEnvelope:
            signatures_ok = False
            continue
        signer = author_key if outgoing else reader_key
        if decoded.envelope.sid != sid or not decoded.verify(signer):
            signatures_ok = False
            continue
        (from_author if outgoing else from_reader).add(message.text)
        offer = decoded.envelope.body.get("offer_hash")
        if decoded.envelope.type in ("accept", "commit") and isinstance(offer, bytes):
            agreed = offer if len(offer) == HASH_SIZE else agreed
    if not from_reader:
        problems.append("no_counterpart_messages")
    if not set(expected_from_author) <= from_author or not set(expected_from_reader) <= (
        from_reader
    ):
        problems.append("missing_messages")
    return BundleReport(
        chain_ok,
        signatures_ok,
        agreed,
        disclosed,
        withheld,
        tuple(dict.fromkeys(problems)),
    )
