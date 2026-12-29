import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from types import MappingProxyType
from typing import Any, Protocol

from envoy.domain.ids import MandateId, OwnerId
from envoy.mandate.ports import MandateNotFound, MandateStateError, MandateStore, StoredMandate
from envoy.mandate.signatures import Purpose
from envoy.protocol.delegation import Delegation


class SigningRejected(PermissionError):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"Signing rejected: {reason}")


@dataclass(frozen=True)
class StoredChallenge:
    id: str
    owner: OwnerId
    purpose: Purpose
    nonce: bytes
    bytes_to_sign: bytes
    expires_at: datetime
    context: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    signature: bytes | None = None
    result: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class EnrollKey:
    owner: OwnerId
    public_key: bytes


@dataclass(frozen=True)
class SetRecovery:
    owner: OwnerId
    current: bytes
    public_key: bytes


@dataclass(frozen=True)
class RecoverOwner:
    owner: OwnerId
    current: bytes
    public_key: bytes
    recovery_key: bytes


@dataclass(frozen=True)
class MandateKeyPolicy:
    required: bool = False
    revision: int = 0


@dataclass(frozen=True)
class SetMandateKeyPolicy:
    owner: OwnerId
    current_key: bytes
    expected_revision: int
    required: bool

    def update(self, key: bytes | None, policy: MandateKeyPolicy) -> MandateKeyPolicy:
        if key != self.current_key:
            raise SigningRejected("stale_key")
        if policy.revision != self.expected_revision:
            raise SigningRejected("stale_version")
        return MandateKeyPolicy(self.required, policy.revision + 1)


@dataclass(frozen=True)
class ActivateMandate:
    owner: OwnerId
    mandate_id: MandateId
    expected_version: int | None
    signature: bytes


@dataclass(frozen=True)
class CancelMandate:
    owner: OwnerId
    mandate_id: MandateId


@dataclass(frozen=True)
class StoreDelegation:
    delegation: Delegation


@dataclass(frozen=True)
class RevokeDelegations:
    owner: OwnerId
    agent_key: bytes


@dataclass(frozen=True)
class NoMutation:
    pass


type Mutation = (
    EnrollKey
    | SetRecovery
    | RecoverOwner
    | SetMandateKeyPolicy
    | ActivateMandate
    | CancelMandate
    | StoreDelegation
    | RevokeDelegations
    | NoMutation
)


class OwnerSigningStore(Protocol):
    async def owner_key(self, owner: OwnerId) -> bytes | None: ...
    async def recovery_key(self, owner: OwnerId) -> bytes | None: ...
    async def mandate_key_policy(self, owner: OwnerId) -> MandateKeyPolicy: ...
    async def publish_platform(
        self, owner: OwnerId, draft: StoredMandate, expected_version: int | None, signature: bytes
    ) -> StoredMandate: ...
    async def put_challenge(self, challenge: StoredChallenge) -> None: ...
    async def get_challenge(self, id: str) -> StoredChallenge | None: ...
    async def redeem(
        self,
        id: str,
        signature: bytes,
        mutation: Mutation,
        result: Mapping[str, Any],
        now: datetime,
    ) -> StoredChallenge: ...
    async def current(self, owner: OwnerId) -> Delegation | None: ...


def check_redeemable(challenge: StoredChallenge | None, signature: bytes, now: datetime) -> bool:
    if challenge is None:
        raise SigningRejected("unknown_challenge")
    if challenge.signature is not None:
        if challenge.signature == signature:
            return False
        raise SigningRejected("challenge_used")
    if now >= challenge.expires_at:
        raise SigningRejected("challenge_expired")
    return True


class InMemoryOwnerSigningStore:
    def __init__(self, mandates: MandateStore) -> None:
        self._mandates = mandates
        self._recovery: dict[OwnerId, bytes] = {}
        self._keys: dict[OwnerId, bytes] = {}
        self._policies: dict[OwnerId, MandateKeyPolicy] = {}
        self._challenges: dict[str, StoredChallenge] = {}
        self._delegations: dict[OwnerId, list[tuple[Delegation, bool]]] = {}
        self._lock = asyncio.Lock()

    async def owner_key(self, owner: OwnerId) -> bytes | None:
        return self._keys.get(owner)

    async def recovery_key(self, owner: OwnerId) -> bytes | None:
        return self._recovery.get(owner)

    async def mandate_key_policy(self, owner: OwnerId) -> MandateKeyPolicy:
        return self._policies.get(owner, MandateKeyPolicy())

    async def publish_platform(
        self, owner: OwnerId, draft: StoredMandate, expected_version: int | None, signature: bytes
    ) -> StoredMandate:
        async with self._lock:
            if (await self.mandate_key_policy(owner)).required:
                raise SigningRejected("signing_required")
            active = await self._mandates.active(owner)
            if draft.owner != owner or (active.version if active else None) != expected_version:
                raise SigningRejected("stale_version")
            try:
                return await self._mandates.activate(draft.id, signature)
            except (MandateStateError, MandateNotFound) as error:
                raise SigningRejected(str(error)) from None

    async def put_challenge(self, challenge: StoredChallenge) -> None:
        if challenge.id in self._challenges:
            raise SigningRejected("duplicate_challenge")
        self._challenges[challenge.id] = challenge

    async def get_challenge(self, id: str) -> StoredChallenge | None:
        return self._challenges.get(id)

    async def _apply(self, mutation: Mutation) -> None:
        match mutation:
            case EnrollKey(owner=owner, public_key=key):
                existing = self._keys.get(owner)
                if existing is not None and existing != key:
                    raise SigningRejected("already_enrolled")
                self._keys[owner] = key
            case SetRecovery() | RecoverOwner():
                owner = mutation.owner
                if self._keys.get(owner) != mutation.current:
                    raise SigningRejected("stale_key")
                if isinstance(mutation, SetRecovery):
                    if owner in self._recovery:
                        raise SigningRejected("recovery_exists")
                    self._recovery[owner] = mutation.public_key
                else:
                    if self._recovery.get(owner) != mutation.recovery_key:
                        raise SigningRejected("bad_recovery")
                    del self._recovery[owner]
                    self._keys[owner] = mutation.public_key
                    self._delegations[owner] = [
                        (d, True) for d, _ in self._delegations.get(owner, [])
                    ]
                    self._challenges = {
                        k: c
                        for k, c in self._challenges.items()
                        if c.owner != owner or c.signature is not None
                    }
            case ActivateMandate():
                try:
                    await self._mandates.activate_signed(
                        mutation.owner,
                        mutation.mandate_id,
                        mutation.expected_version,
                        mutation.signature,
                    )
                except (MandateStateError, MandateNotFound) as error:
                    raise SigningRejected(str(error)) from None
            case SetMandateKeyPolicy(owner=owner):
                self._policies[owner] = mutation.update(
                    self._keys.get(owner), await self.mandate_key_policy(owner)
                )
            case CancelMandate(owner=owner, mandate_id=mandate_id):
                if not await self._mandates.cancel(owner, mandate_id):
                    raise SigningRejected("stale_version")
            case StoreDelegation(delegation=delegation):
                self._delegations.setdefault(delegation.owner_id, []).append((delegation, False))
            case RevokeDelegations(owner=owner, agent_key=key):
                self._delegations[owner] = [
                    (delegation, revoked or delegation.agent_key == key)
                    for delegation, revoked in self._delegations.get(owner, [])
                ]
            case NoMutation():
                pass

    async def redeem(
        self,
        id: str,
        signature: bytes,
        mutation: Mutation,
        result: Mapping[str, Any],
        now: datetime,
    ) -> StoredChallenge:
        async with self._lock:
            challenge = self._challenges.get(id)
            if not check_redeemable(challenge, signature, now):
                assert challenge is not None
                return challenge
            assert challenge is not None
            await self._apply(mutation)
            redeemed = replace(
                challenge, signature=signature, result=MappingProxyType(dict(result))
            )
            self._challenges[id] = redeemed
            return redeemed

    async def current(self, owner: OwnerId) -> Delegation | None:
        active = [
            delegation for delegation, revoked in self._delegations.get(owner, []) if not revoked
        ]
        return active[-1] if active else None
