import asyncio
import base64
import hmac
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from secrets import token_urlsafe
from typing import Any, Protocol, cast
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import UUID

import structlog
from aiohttp import web
from pydantic import TypeAdapter, ValidationError

from envoy.app.admin_invites import PAGE_SIZE, USERNAME, AccessRole
from envoy.app.caila_models import CailaModels
from envoy.app.meeting_bookings import MeetingBookings
from envoy.app.meeting_preferences import (
    DEFAULT_CONFIRMATION_TIMEOUT_MINUTES,
    MeetingPreferenceOverrides,
    MeetingPreferenceStore,
    minimum_duration,
)
from envoy.app.owner_signing import (
    ActivateMandate,
    CancelMandate,
    EnrollKey,
    Mutation,
    NoMutation,
    OwnerSigningStore,
    RecoverOwner,
    RevokeDelegations,
    SetMandateKeyPolicy,
    SetRecovery,
    SigningRejected,
    StoredChallenge,
    StoreDelegation,
)
from envoy.app.personal_calendar import (
    CalendarLinks,
    CalendarSnapshot,
    CalendarSync,
    CalendarUnavailable,
    YandexCalendar,
)
from envoy.app.personal_plan import SUBSCRIPTION_PRICE, PersonalAccess
from envoy.app.summary_settings import SummaryOverrides, SummarySettings
from envoy.app.system_status import SystemStatus
from envoy.crypto.keys import PublicKey, SigningKey
from envoy.domain.ids import AgentId, MandateId, OfferHash, OwnerId, SessionId, owner_for_user
from envoy.domain.meeting import DEFAULT_MEETING_MINUTES
from envoy.locale import tr
from envoy.mandate.commitment import attestation_bytes, commitment_digest
from envoy.mandate.ports import MandateNotFound, MandateStore, StoredMandate
from envoy.mandate.schema import Mandate
from envoy.mandate.signatures import (
    PURPOSES,
    Choice,
    Purpose,
    cancel_mandate_bytes,
    enroll_bytes,
    escalation_bytes,
    mandate_bytes,
    mandate_policy_bytes,
    recovery_bytes,
    revoke_key_bytes,
)
from envoy.observability.metrics import miniapp_metrics, observe
from envoy.ports.clock import Clock
from envoy.ports.rng import Rng
from envoy.protocol.delegation import (
    Delegation,
    delegation_bytes,
    delegation_from_map,
    delegation_map,
)

logger = structlog.get_logger()
CHALLENGE_TTL = timedelta(minutes=10)
INIT_DATA_MAX_AGE = timedelta(hours=1)
GRAFANA_TICKET_TTL = timedelta(minutes=1)
GRAFANA_MAX_TICKETS = 1024
GRAFANA_LOGIN_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
DELEGATION_TTL = timedelta(days=30)
MEETING_PREFERENCE_OVERRIDES = TypeAdapter(MeetingPreferenceOverrides)
SUMMARY_OVERRIDES = TypeAdapter(SummaryOverrides)


def miniapp_static_path(configured: str | None) -> Path:
    if configured is not None:
        return Path(configured)
    bundled = Path(__file__).resolve().parents[1] / "_miniapp"
    return bundled if bundled.is_dir() else Path("miniapp/dist")


class InitDataError(PermissionError):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"Invalid Mini App init data: {reason}")


@dataclass(frozen=True)
class TelegramUser:
    id: int
    auth_date: datetime


def validate_init_data(
    raw: str, bot_token: str, now: datetime, max_age: timedelta = INIT_DATA_MAX_AGE
) -> TelegramUser:
    try:
        pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        raise InitDataError("malformed") from None
    fields: dict[str, str] = {}
    for key, value in pairs:
        if key in fields:
            raise InitDataError("duplicate_field")
        fields[key] = value
    supplied = fields.pop("hash", None)
    if supplied is None:
        raise InitDataError("missing_hash")
    check = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    secret = hmac.new(b"WebAppData", bot_token.encode(), sha256).digest()
    expected = hmac.new(secret, check.encode(), sha256).hexdigest()
    if not supplied.isascii() or not hmac.compare_digest(expected, supplied):
        raise InitDataError("bad_hash")
    try:
        auth_date = datetime.fromtimestamp(int(fields["auth_date"]), UTC)
        user = json.loads(fields["user"])
        user_id = int(user["id"])
    except KeyError, ValueError, TypeError:
        raise InitDataError("missing_user") from None
    if now - auth_date > max_age or auth_date - now > timedelta(minutes=1):
        raise InitDataError("expired")
    return TelegramUser(user_id, auth_date)


def sign_init_data(fields: Mapping[str, str], bot_token: str) -> str:
    from urllib.parse import urlencode

    check = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    secret = hmac.new(b"WebAppData", bot_token.encode(), sha256).digest()
    digest = hmac.new(secret, check.encode(), sha256).hexdigest()
    return urlencode({**fields, "hash": digest})


@dataclass(frozen=True)
class SigningChallenge:
    id: str
    purpose: Purpose
    bytes_to_sign: bytes
    expires_at: datetime


class EscalationGateway(Protocol):
    @property
    def owner_id(self) -> OwnerId: ...

    async def pending_escalation(
        self, sid: SessionId
    ) -> tuple[int, OfferHash, datetime] | None: ...
    async def resolve_signed(self, sid: SessionId, cause: int, approve: bool) -> str: ...


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64(text: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except ValueError, TypeError:
        raise SigningRejected("bad_encoding") from None


class OwnerApi:
    def __init__(
        self,
        store: OwnerSigningStore,
        mandates: MandateStore,
        clock: Clock,
        rng: Rng,
        bot_token: str,
        owner_users: frozenset[int],
        *,
        agent_key: bytes,
        agent_id: AgentId,
        bot_id: int,
        platform_signer: SigningKey | None = None,
        meetings: Callable[[OwnerId], Awaitable[list[dict[str, object]]]] | None = None,
        cancel_meeting: Callable[[OwnerId, SessionId], Awaitable[bool]] | None = None,
        set_meeting_reminder: (
            Callable[[OwnerId, SessionId, bool], Awaitable[dict[str, str | None] | None]] | None
        ) = None,
        escalations: EscalationGateway | None = None,
        init_max_age: timedelta = INIT_DATA_MAX_AGE,
        delegation_ttl: timedelta = DELEGATION_TTL,
        access: PersonalAccess | None = None,
        calendar_links: CalendarLinks | None = None,
        meeting_bookings: MeetingBookings | None = None,
        meeting_preferences: MeetingPreferenceStore | None = None,
        summary_settings: SummarySettings | None = None,
        caila_models: CailaModels | None = None,
        summary_timezone: str = "UTC",
        grafana_url: str | None = None,
        grafana_auth_proxy: bool = False,
        system_status: SystemStatus | None = None,
    ) -> None:
        self._store = store
        self._mandates = mandates
        self._clock = clock
        self._rng = rng
        self._token = bot_token
        self._owners = {owner_for_user(user): user for user in owner_users}
        self._agent_key = agent_key
        self._agent_id = agent_id
        self._bot_id = bot_id
        self._platform_signer = platform_signer
        self._meetings = meetings
        self._cancel_meeting = cancel_meeting
        self._set_meeting_reminder = set_meeting_reminder
        self._escalations = escalations
        self._init_max_age = init_max_age
        self._delegation_ttl = delegation_ttl
        self._access = access
        self._calendar_links = calendar_links
        self._meeting_bookings = meeting_bookings
        self._meeting_preferences = meeting_preferences
        self._summary_settings = summary_settings
        self._caila_models = caila_models
        self._summary_timezone = summary_timezone
        self._grafana_url = grafana_url
        self._grafana_auth_proxy = grafana_auth_proxy
        self._grafana_tickets: dict[str, tuple[int, datetime]] = {}
        self._system_status = system_status

    def authenticate(self, init_data: str) -> OwnerId:
        user = validate_init_data(init_data, self._token, self._clock.now(), self._init_max_age)
        owner = owner_for_user(user.id)
        if owner not in self._owners:
            raise InitDataError("not_owner")
        return owner

    @staticmethod
    def schema() -> dict[str, Any]:
        return Mandate.model_json_schema()

    async def active(self, owner: OwnerId) -> dict[str, Any]:
        stored = await self._mandates.active(owner)
        previous = await self._mandates.previous_week_schedule(owner)
        expiry = None if stored is None else stored.expires_at
        key = await self._store.owner_key(owner)
        delegation = await self._store.current(owner)
        recovery = await self._store.recovery_key(owner)
        policy = await self._store.mandate_key_policy(owner)
        return {
            "enrolled": key is not None,
            "mandate_key_required": policy.required,
            "owner_key": b64(key) if key else None,
            "recovery_key": b64(recovery) if recovery else None,
            "previous_schedule": (
                None
                if previous is None or (stored is not None and previous.id == stored.id)
                else previous.mandate.model_dump(mode="json")
            ),
            "mandate": (
                None
                if stored is None
                else {
                    "id": str(stored.id),
                    "version": stored.version,
                    "attestation": stored.attestation,
                    **({"expires_at": expiry.isoformat()} if expiry is not None else {}),
                    "body": stored.mandate.model_dump(mode="json"),
                }
            ),
            "delegation": (
                None
                if delegation is None
                else {
                    "mandate_id": str(delegation.mandate_id),
                    "version": delegation.version,
                    "expires_at": delegation.expires_at.isoformat(),
                }
            ),
        }

    def _nonce(self) -> bytes:
        return self._rng.token_bytes(16)

    def _id(self) -> str:
        return b64(self._rng.token_bytes(18))

    async def create_challenge(
        self, owner: OwnerId, purpose: str, params: Mapping[str, Any]
    ) -> SigningChallenge:
        if purpose not in PURPOSES:
            raise SigningRejected("unknown_purpose")
        now = self._clock.now()
        challenge_id = self._id()
        nonce = self._nonce()
        payload, context = await self._prepare(owner, purpose, params, challenge_id, nonce)
        challenge = StoredChallenge(
            id=challenge_id,
            owner=owner,
            purpose=purpose,
            nonce=nonce,
            bytes_to_sign=payload,
            expires_at=now + CHALLENGE_TTL,
            context=context,
        )
        await self._store.put_challenge(challenge)
        return SigningChallenge(challenge_id, challenge.purpose, payload, challenge.expires_at)

    async def _active_for_preview(
        self, owner: OwnerId, params: Mapping[str, Any]
    ) -> StoredMandate | None:
        active = await self._mandates.active(owner)
        actual = None if active is None else str(active.id)
        if "expected_mandate_id" in params and params["expected_mandate_id"] != actual:
            raise SigningRejected("stale_version")
        return active

    async def _draft(
        self, owner: OwnerId, params: Mapping[str, Any], active: StoredMandate | None
    ) -> StoredMandate:
        if params.get("copy_active"):
            if active is None:
                raise SigningRejected("no_active_mandate")
            return await self._mandates.save_draft(owner, active.mandate, self._rng.token_bytes(32))
        if "body" in params:
            try:
                mandate = Mandate.model_validate(params["body"])
            except ValueError:
                raise SigningRejected("invalid_mandate") from None
            return await self._mandates.save_draft(owner, mandate, self._rng.token_bytes(32))
        try:
            draft = await self._mandates.get(MandateId(UUID(str(params["mandate_id"]))))
        except KeyError, ValueError, MandateNotFound:
            raise SigningRejected("unknown_mandate") from None
        if draft.owner != owner or draft.status != "draft":
            raise SigningRejected("not_a_draft")
        return draft

    async def _prepare(
        self,
        owner: OwnerId,
        purpose: Purpose,
        params: Mapping[str, Any],
        challenge: str,
        nonce: bytes,
    ) -> tuple[bytes, dict[str, Any]]:
        match purpose:
            case "set_recovery" | "recover_owner":
                current_key = await self._store.owner_key(owner)
                if current_key is None:
                    raise SigningRejected("not_enrolled")
                backup = await self._store.recovery_key(owner)
                target = unb64(str(params.get("public_key", "")))
                if len(target) != 32 or target in (current_key, backup):
                    raise SigningRejected("bad_key")
                if purpose == "set_recovery" and backup is not None:
                    raise SigningRejected("recovery_exists")
                if purpose == "recover_owner" and backup is None:
                    raise SigningRejected("bad_recovery")
                return recovery_bytes(owner, purpose, current_key, target, challenge, nonce), {
                    "current": current_key,
                    "public_key": target,
                    "recovery_key": backup,
                }
            case "enroll":
                key = unb64(str(params.get("public_key", "")))
                if len(key) != 32:
                    raise SigningRejected("bad_key")
                existing = await self._store.owner_key(owner)
                if existing is not None and existing != key:
                    raise SigningRejected("already_enrolled")
                return enroll_bytes(owner, key, challenge, nonce), {"public_key": key}
            case "mandate":
                active = await self._active_for_preview(owner, params)
                draft = await self._draft(owner, params, active)
                expected = None if active is None else active.version
                payload = mandate_bytes(
                    owner, draft.id, draft.version, draft.mandate, challenge, nonce
                )
                return payload, {"mandate_id": draft.id, "expected_version": expected}
            case "mandate_policy":
                required = params.get("required")
                if not isinstance(required, bool):
                    raise SigningRejected("invalid_policy")
                current_key = await self._store.owner_key(owner)
                if current_key is None:
                    raise SigningRejected("not_enrolled")
                policy = await self._store.mandate_key_policy(owner)
                return mandate_policy_bytes(owner, required, policy.revision, challenge, nonce), {
                    "required": required,
                    "revision": policy.revision,
                    "key": current_key,
                }
            case "cancel_mandate":
                active = await self._active_for_preview(owner, params)
                if active is None or "expected_mandate_id" not in params:
                    raise SigningRejected("stale_version")
                payload = cancel_mandate_bytes(owner, active.id, active.version, challenge, nonce)
                return payload, {"mandate_id": active.id}
            case "delegate":
                delegation = await self._delegation(owner, params)
                return delegation_bytes(delegation), {"delegation": delegation_map(delegation)}
            case "escalation":
                return await self._escalation(owner, params, challenge, nonce)
            case "revoke_key":
                current = await self._store.current(owner)
                if current is None:
                    raise SigningRejected("no_delegation")
                revision = int(self._clock.now().timestamp())
                payload = revoke_key_bytes(owner, current.agent_key, revision, challenge, nonce)
                return payload, {"agent_key": current.agent_key}

    async def _delegation(self, owner: OwnerId, params: Mapping[str, Any]) -> Delegation:
        key = await self._store.owner_key(owner)
        active = await self._active_for_preview(owner, params)
        if key is None:
            raise SigningRejected("not_enrolled")
        if active is None or active.attestation != "owner":
            raise SigningRejected("mandate_not_signed")
        expires = self._clock.now() + self._delegation_ttl
        mandate_expiry = active.expires_at
        return Delegation(
            owner_id=owner,
            owner_key=key,
            agent_id=self._agent_id,
            bot_id=self._bot_id,
            agent_key=self._agent_key,
            mandate_id=active.id,
            version=active.version,
            commitment=commitment_digest(active.mandate, active.salt),
            expires_at=expires if mandate_expiry is None else min(expires, mandate_expiry),
        )

    async def _escalation(
        self, owner: OwnerId, params: Mapping[str, Any], challenge: str, nonce: bytes
    ) -> tuple[bytes, dict[str, Any]]:
        if self._escalations is None or self._escalations.owner_id != owner:
            raise SigningRejected("no_escalations")
        try:
            sid = SessionId(UUID(str(params["sid"])))
            choice = cast(Choice, str(params["choice"]))
        except KeyError, ValueError:
            raise SigningRejected("bad_escalation") from None
        if choice not in ("approve", "decline"):
            raise SigningRejected("bad_escalation")
        pending = await self._escalations.pending_escalation(sid)
        if pending is None:
            raise SigningRejected("no_pending_escalation")
        cause, offer_hash, expires = pending
        payload = escalation_bytes(owner, sid, cause, offer_hash, choice, expires, challenge, nonce)
        context = {"sid": sid, "cause": cause, "offer_hash": offer_hash, "choice": choice}
        return payload, context

    async def confirm(
        self, owner: OwnerId, challenge_id: str, signature: bytes
    ) -> Mapping[str, Any]:
        challenge = await self._store.get_challenge(challenge_id)
        if challenge is None or challenge.owner != owner:
            raise SigningRejected("unknown_challenge")
        if challenge.signature is not None and challenge.signature == signature:
            return challenge.result or {}
        key = (
            challenge.context["public_key"]
            if challenge.purpose == "enroll"
            else await self._store.owner_key(owner)
        )
        if key is None:
            raise SigningRejected("not_enrolled")
        if challenge.purpose == "recover_owner":
            backup = await self._store.recovery_key(owner)
            if (
                backup is None
                or backup != challenge.context["recovery_key"]
                or len(signature) != 128
                or not PublicKey.from_bytes(backup).verify(challenge.bytes_to_sign, signature[:64])
                or not PublicKey.from_bytes(challenge.context["public_key"]).verify(
                    challenge.bytes_to_sign, signature[64:]
                )
            ):
                raise SigningRejected("bad_recovery")
        elif not PublicKey.from_bytes(key).verify(challenge.bytes_to_sign, signature):
            raise SigningRejected("bad_signature")
        mutation, result = await self._mutation(owner, challenge, signature)
        redeemed = await self._store.redeem(
            challenge_id, signature, mutation, result, self._clock.now()
        )
        if challenge.purpose == "escalation" and self._escalations is not None:
            context = challenge.context
            answer = await self._escalations.resolve_signed(
                SessionId(context["sid"]), int(context["cause"]), context["choice"] == "approve"
            )
            return {**(redeemed.result or {}), "answer": answer}
        return redeemed.result or {}

    async def _mutation(
        self, owner: OwnerId, challenge: StoredChallenge, signature: bytes
    ) -> tuple[Mutation, dict[str, Any]]:
        context = challenge.context
        match challenge.purpose:
            case "set_recovery":
                return SetRecovery(owner, context["current"], context["public_key"]), {
                    "configured": True
                }
            case "recover_owner":
                return RecoverOwner(
                    owner, context["current"], context["public_key"], context["recovery_key"]
                ), {"recovered": True}
            case "enroll":
                return EnrollKey(owner, context["public_key"]), {"enrolled": True}
            case "mandate":
                mandate_id = MandateId(context["mandate_id"])
                return (
                    ActivateMandate(owner, mandate_id, context["expected_version"], signature),
                    {"mandate_id": str(mandate_id)},
                )
            case "mandate_policy":
                required = context["required"]
                return SetMandateKeyPolicy(owner, context["key"], context["revision"], required), {
                    "mandate_key_required": required
                }
            case "cancel_mandate":
                mandate_id = MandateId(context["mandate_id"])
                return CancelMandate(owner, mandate_id), {"cancelled": str(mandate_id)}
            case "delegate":
                delegation = delegation_from_map({**context["delegation"], "signature": signature})
                return StoreDelegation(delegation), {"delegated": delegation.version}
            case "escalation":
                pending = None
                if self._escalations is not None and self._escalations.owner_id == owner:
                    pending = await self._escalations.pending_escalation(SessionId(context["sid"]))
                if pending is None or pending[:2] != (context["cause"], context["offer_hash"]):
                    raise SigningRejected("stale_escalation")
                return NoMutation(), {"choice": context["choice"]}
            case "revoke_key":
                return RevokeDelegations(owner, context["agent_key"]), {"revoked": True}

    def app(self, static: Path | None = None) -> web.Application:
        app = web.Application(middlewares=[miniapp_metrics])

        async def liveness(_: web.Request) -> web.Response:
            return web.Response(text="ok")

        app.router.add_get("/livez", liveness)
        if self._system_status is not None and self._system_status.diagnostics is not None:
            status = self._system_status
            diagnostics = status.diagnostics
            assert diagnostics is not None

            async def monitor(_: web.Application) -> AsyncIterator[None]:
                task = asyncio.create_task(diagnostics.monitor(status.sample))
                try:
                    yield
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

            app.cleanup_ctx.append(monitor)
        if static is not None and (static / "index.html").is_file():
            index = static / "index.html"

            async def page(request: web.Request) -> web.FileResponse:
                return web.FileResponse(index)

            app.router.add_get("/app/", page)
            app.router.add_static("/app/assets/", static / "assets")
        if self._access is not None and self._calendar_links is not None:
            app.router.add_route("GET", "/miniapp/profile/calendar", self._http_calendar)
            app.router.add_route("PUT", "/miniapp/profile/calendar", self._http_calendar)
            app.router.add_route("PATCH", "/miniapp/profile/calendar", self._http_calendar)
            app.router.add_route("DELETE", "/miniapp/profile/calendar", self._http_calendar)
            if isinstance(self._calendar_links, CalendarSync):
                app.router.add_post("/miniapp/profile/calendar/sync", self._http_calendar)
        if self._access is not None:
            app.router.add_get("/miniapp/profile/subscription", self._http_subscription)
            app.router.add_post("/miniapp/profile/subscription", self._http_subscription)
            if self._system_status is not None:
                app.router.add_get("/miniapp/admin/status", self._http_system_status)
            if self._grafana_auth_proxy and self._grafana_url is not None:
                app.router.add_post("/miniapp/admin/grafana/login", self._http_grafana_login)
                app.router.add_get(
                    "/miniapp/admin/grafana/redeem", self._http_grafana_redeem, allow_head=False
                )
        if self._access is not None and self._summary_settings is not None:
            app.router.add_get("/miniapp/admin/settings", self._http_admin_settings)
            app.router.add_patch("/miniapp/admin/settings", self._http_admin_settings)
            if self._caila_models is not None:
                app.router.add_patch("/miniapp/admin/settings/model", self._http_admin_model)
            app.router.add_post(
                "/miniapp/admin/{kind:invites|member-invites}", self._http_create_invite
            )
            app.router.add_delete("/miniapp/admin/invites", self._http_reset_invites)
            app.router.add_get("/miniapp/admin/{directory:users|members}", self._http_admin_users)
            path = r"/miniapp/admin/{directory:users|members}/{user_id:[1-9][0-9]{0,15}}"
            app.router.add_put(path, self._http_admin_users)
            app.router.add_delete(path, self._http_admin_users)
        if self._meetings is not None:
            app.router.add_get("/miniapp/meetings", self._http_meetings)
        if self._cancel_meeting is not None:
            app.router.add_delete("/miniapp/meetings/{id}", self._http_cancel_meeting)
        if self._set_meeting_reminder is not None:
            app.router.add_patch("/miniapp/meetings/{id}/reminder", self._http_meeting_reminder)
        if self._meeting_preferences is not None:
            app.router.add_get("/miniapp/meeting-preferences", self._http_meeting_preferences)
            app.router.add_patch("/miniapp/meeting-preferences", self._http_meeting_preferences)
        app.router.add_get("/miniapp/mandates/schema", self._http_schema)
        app.router.add_get("/miniapp/mandates/active", self._http_active)
        if self._platform_signer is not None:
            app.router.add_post("/miniapp/mandates/publish", self._http_publish)
        app.router.add_post("/miniapp/challenges", self._http_challenge)
        app.router.add_post("/miniapp/challenges/{id}/signature", self._http_signature)
        return app

    def _user(self, request: web.Request) -> TelegramUser:
        scheme, _, data = request.headers.get("Authorization", "").partition(" ")
        if scheme != "tma" or not data:
            raise web.HTTPUnauthorized()
        try:
            return validate_init_data(data, self._token, self._clock.now(), self._init_max_age)
        except InitDataError as error:
            logger.info("miniapp_auth_rejected", reason=error.reason)
            raise web.HTTPUnauthorized() from None

    async def _owner(self, request: web.Request) -> OwnerId:
        user = self._user(request)
        owner = owner_for_user(user.id)
        if self._access is not None:
            if not await self._access.allows(user.id):
                raise web.HTTPForbidden(
                    text='{"error":"subscription_required"}', content_type="application/json"
                )
        elif owner not in self._owners:
            raise web.HTTPUnauthorized()
        return owner

    async def _http_subscription(self, request: web.Request) -> web.Response:
        user = self._user(request).id
        access = self._access
        assert access is not None
        headers = {"Cache-Control": "no-store"}
        if await access.is_admin(user) or await access.admin_invites.has_app_access(user):
            return web.json_response({"included": True}, headers=headers)
        now = access.clock.now()
        if request.method == "POST":
            subscription = await access.subscriptions.pay(user, now)
        else:
            subscription = await access.subscriptions.get(user)
        return web.json_response(
            {
                "included": False,
                "active": subscription.active(now),
                "expires_at": (
                    None if subscription.expires_at is None else subscription.expires_at.isoformat()
                ),
                "price": SUBSCRIPTION_PRICE,
            },
            headers=headers,
        )

    async def _http_create_invite(self, request: web.Request) -> web.Response:
        actor = self._user(request).id
        access = self._access
        assert access is not None
        raw = (await self._json(request)).get("username")
        username = raw.strip().removeprefix("@") if isinstance(raw, str) else ""
        if not USERNAME.fullmatch(username):
            raise web.HTTPBadRequest()
        role: AccessRole = "user" if request.match_info["kind"] == "member-invites" else "admin"
        code = await access.issue_admin_invite(actor, username, role=role)
        if code is None:
            raise web.HTTPForbidden()
        return web.json_response(
            {"command": f"/start {code}"}, headers={"Cache-Control": "no-store"}
        )

    async def _http_reset_invites(self, request: web.Request) -> web.Response:
        actor = self._user(request).id
        access = self._access
        assert access is not None
        if not await access.is_admin(actor):
            raise web.HTTPForbidden()
        await access.admin_invites.reset_invites()
        logger.info("admin_invites_reset", actor=actor)
        return web.json_response({"reset": True}, headers={"Cache-Control": "no-store"})

    async def _http_admin_users(self, request: web.Request) -> web.Response:
        actor = self._user(request).id
        access = self._access
        assert access is not None
        if not await access.is_admin(actor):
            raise web.HTTPForbidden()
        role: AccessRole = "user" if request.match_info["directory"] == "members" else "admin"
        protected = access.admins | {actor}
        store = access.admin_invites
        headers = {"Cache-Control": "no-store"}
        if "user_id" in request.match_info:
            target = int(request.match_info["user_id"])
            if target in protected:
                raise web.HTTPForbidden()
            enabled = request.method == "PUT"
            if not await store.set_access(target, enabled, role=role):
                raise web.HTTPNotFound()
            logger.info(
                "admin_access_updated", actor=actor, target=target, role=role, granted=enabled
            )
            return web.json_response({role: enabled}, headers=headers)
        query = request.query.get("q", "").strip().removeprefix("@")
        after = request.query.get("after", "0")
        if len(query) > 160 or len(after) > 16 or not after.isascii() or not after.isdecimal():
            raise web.HTTPBadRequest()
        flag = "granted" if role == "user" else "admins"
        users = await store.users(
            request.query.get(flag) == "1", query, protected, int(after), role=role
        )
        return web.json_response(
            {"users": [asdict(user) for user in users[:PAGE_SIZE]], "more": len(users) > PAGE_SIZE},
            headers=headers,
        )

    async def _http_meeting_preferences(self, request: web.Request) -> web.Response:
        owner = await self._owner(request)
        preferences = self._meeting_preferences
        assert preferences is not None
        overrides = await preferences.get(owner)
        if request.method == "PATCH":
            body = await self._json(request)
            try:
                changes = MEETING_PREFERENCE_OVERRIDES.validate_python(
                    body, strict=True, extra="forbid"
                )
            except ValidationError:
                raise web.HTTPBadRequest() from None
            if "default_duration_minutes" in changes or "minimum_duration_minutes" in changes:
                preferred = changes.get(
                    "default_duration_minutes",
                    overrides.get("default_duration_minutes", DEFAULT_MEETING_MINUTES),
                )
                minimum = changes.get("minimum_duration_minutes", minimum_duration(overrides))
                if minimum > preferred:
                    raise web.HTTPBadRequest()
                changes["default_duration_minutes"] = preferred
                changes["minimum_duration_minutes"] = minimum
            await preferences.update(owner, changes)
            overrides = await preferences.get(owner)

        defaults = {
            "auto_meeting_title": False,
            "confirm_before_agreeing": True,
            "private_calendar": False,
            "keep_across_weeks": False,
            "default_duration_minutes": DEFAULT_MEETING_MINUTES,
            "minimum_duration_minutes": minimum_duration(overrides),
            "confirmation_timeout_minutes": DEFAULT_CONFIRMATION_TIMEOUT_MINUTES,
        }
        if len(overrides) < len(defaults):
            stored = await self._mandates.active(owner)
            if stored is not None and stored.mandate.template == "meeting":
                mandate = stored.mandate
                defaults = {
                    **defaults,
                    "confirm_before_agreeing": "accept_deal" in mandate.escalation.always,
                    "private_calendar": mandate.privacy is not None and mandate.privacy.psi_slots,
                    "keep_across_weeks": mandate.keep_across_weeks,
                    "default_duration_minutes": DEFAULT_MEETING_MINUTES,
                }
        return web.json_response({**defaults, **overrides}, headers={"Cache-Control": "no-store"})

    async def _http_system_status(self, request: web.Request) -> web.Response:
        user = self._user(request)
        access, status = self._access, self._system_status
        assert access is not None
        assert status is not None
        if not await access.is_admin(user.id):
            raise web.HTTPForbidden()
        headers = {"Cache-Control": "no-store"}
        if request.method == "HEAD":
            return web.Response(headers=headers)
        payload = dict(await status.check())
        with suppress(PackageNotFoundError):
            payload["server_version"] = version("envoy")
        return web.json_response(payload, headers=headers)

    async def _http_grafana_login(self, request: web.Request) -> web.Response:
        user = self._user(request)
        access, dashboard = self._access, self._grafana_url
        assert access is not None
        assert dashboard is not None
        if not await access.is_admin(user.id):
            raise web.HTTPForbidden()

        now = self._clock.now()
        self._grafana_tickets = {
            ticket: entry for ticket, entry in self._grafana_tickets.items() if entry[1] > now
        }
        if len(self._grafana_tickets) >= GRAFANA_MAX_TICKETS:
            raise web.HTTPTooManyRequests(headers=GRAFANA_LOGIN_HEADERS)
        ticket = token_urlsafe(32)
        self._grafana_tickets[ticket] = (user.id, now + GRAFANA_TICKET_TTL)

        url = urlsplit(dashboard)._replace(
            path="/envoy-login", query=urlencode({"ticket": ticket}), fragment=""
        )
        return web.json_response({"url": url.geturl()}, headers=GRAFANA_LOGIN_HEADERS)

    async def _http_grafana_redeem(self, request: web.Request) -> web.Response:
        access, dashboard = self._access, self._grafana_url
        assert access is not None
        assert dashboard is not None
        entry = self._grafana_tickets.pop(request.headers.get("X-Envoy-Grafana-Ticket", ""), None)
        if entry is None or entry[1] <= self._clock.now():
            raise web.HTTPUnauthorized(
                text=tr("grafana.expired_link"),
                headers=GRAFANA_LOGIN_HEADERS,
            )
        user_id, _ = entry
        if not await access.is_admin(user_id):
            raise web.HTTPForbidden(headers=GRAFANA_LOGIN_HEADERS)
        return web.Response(
            status=204,
            headers={
                **GRAFANA_LOGIN_HEADERS,
                "X-Webauth-User": f"envoy-telegram-{user_id}",
                "X-Envoy-Grafana-Dashboard": dashboard,
            },
        )

    async def _http_admin_settings(self, request: web.Request) -> web.Response:
        user = self._user(request)
        access, settings = self._access, self._summary_settings
        assert access is not None
        assert settings is not None
        if not await access.is_admin(user.id):
            raise web.HTTPForbidden()
        if request.method == "PATCH":
            body = await self._json(request)
            try:
                changes = SUMMARY_OVERRIDES.validate_python(body, strict=True, extra="forbid")
            except ValidationError:
                raise web.HTTPBadRequest() from None
            with observe("admin", "settings_write"):
                await settings.store.update(changes)
            logger.info("admin_settings_updated", fields=sorted(changes))
        enabled, hour = await settings.get()
        models = self._caila_models
        return web.json_response(
            {
                "summary_enabled": enabled,
                "summary_hour": hour,
                "summary_timezone": self._summary_timezone,
                "grafana_url": self._grafana_url,
                "grafana_auth_proxy": self._grafana_auth_proxy,
                "caila": (
                    None
                    if models is None
                    else {"model": await models.current(), "available": models.available}
                ),
            },
            headers={"Cache-Control": "no-store"},
        )

    async def _http_admin_model(self, request: web.Request) -> web.Response:
        user = self._user(request)
        access, models = self._access, self._caila_models
        assert access is not None
        assert models is not None
        if not await access.is_admin(user.id):
            raise web.HTTPForbidden()
        body = await self._json(request)
        model = body.get("model")
        if body.keys() != {"model"} or not isinstance(model, str) or model not in models.available:
            raise web.HTTPBadRequest()
        with observe("admin", "model_write"):
            await models.store.set(model)
        logger.info("admin_caila_model_updated", actor=user.id, model=model)
        return web.json_response({"model": model}, headers={"Cache-Control": "no-store"})

    async def _calendar_snapshot(
        self, owner: OwnerId, snapshot: CalendarSnapshot
    ) -> dict[str, Any]:
        window = snapshot.availability.window
        reserved = (
            await self._meeting_bookings.busy(owner, window, None)
            if self._meeting_bookings is not None
            else ()
        )
        return {
            "checked_at": snapshot.checked_at.isoformat(),
            "checked_from": window[0].isoformat(),
            "checked_until": window[1].isoformat(),
            "blocked_slots": len(snapshot.blocked_slots),
            "busy_intervals": [
                [start.isoformat(), end.isoformat()] for start, end in snapshot.busy_intervals
            ],
            "complete": snapshot.availability.occupied is not None,
            **(
                {
                    "reserved_intervals": [
                        [start.isoformat(), end.isoformat()] for start, end in reserved
                    ]
                }
                if reserved
                else {}
            ),
        }

    async def _http_calendar(self, request: web.Request) -> web.Response:
        user = self._user(request)
        owner = owner_for_user(user.id)
        access, links = self._access, self._calendar_links
        assert access is not None
        assert links is not None
        if request.method == "DELETE":
            await links.set(owner, None)
            return web.json_response({"connected": False})
        if request.method == "PATCH":
            body = await self._json(request)
            enabled = body.get("enabled")
            if body.keys() != {"enabled"} or not isinstance(enabled, bool):
                raise web.HTTPBadRequest()
            if enabled and not await access.allows(user.id):
                return web.json_response({"error": "subscription_required"}, status=403)
            if not await links.set_enabled(owner, enabled):
                return web.json_response({"error": "calendar_not_connected"}, status=409)
            return web.json_response({"connected": enabled, "configured": True})
        if not await access.allows(user.id):
            return web.json_response({"error": "subscription_required"}, status=403)
        if request.method == "GET":
            try:
                calendar = await links.get(owner)
            except CalendarUnavailable:
                return web.json_response({"error": "calendar_unavailable"}, status=502)
            snapshot = (
                links.snapshot(owner, calendar)
                if isinstance(links, CalendarSync) and calendar is not None
                else None
            )
            return web.json_response(
                {
                    "connected": calendar is not None,
                    **(
                        {"configured": True}
                        if calendar is None and await links.configured(owner)
                        else {}
                    ),
                    **(
                        await self._calendar_snapshot(owner, snapshot)
                        if snapshot is not None
                        else {}
                    ),
                },
                headers={"Cache-Control": "no-store"},
            )
        if request.method == "POST":
            assert isinstance(links, CalendarSync)
            try:
                snapshot = await links.sync(owner)
            except CalendarUnavailable:
                return web.json_response({"error": "calendar_unavailable"}, status=502)
            if snapshot is None:
                return web.json_response({"error": "calendar_not_connected"}, status=409)
            return web.json_response(
                {
                    "connected": True,
                    **await self._calendar_snapshot(owner, snapshot),
                },
                headers={"Cache-Control": "no-store"},
            )

        body = await self._json(request)
        url, login, password = body.get("url"), body.get("login"), body.get("password")
        if not (
            isinstance(url, str)
            and 0 < len(url) <= 512
            and isinstance(login, str)
            and 0 < len(login) <= 254
            and isinstance(password, str)
            and 0 < len(password) <= 128
        ):
            return web.json_response({"error": "invalid_calendar"}, status=400)
        try:
            calendar = YandexCalendar(url.strip(), login.strip(), password.strip())
        except ValueError:
            return web.json_response({"error": "invalid_calendar"}, status=400)
        try:
            await calendar.busy((self._clock.now(),))
        except CalendarUnavailable:
            return web.json_response({"error": "calendar_unavailable"}, status=502)
        await links.set(owner, calendar)
        return web.json_response({"connected": True})

    async def _http_schema(self, request: web.Request) -> web.Response:
        await self._owner(request)
        return web.json_response(self.schema())

    async def _http_meetings(self, request: web.Request) -> web.Response:
        owner = await self._owner(request)
        assert self._meetings is not None
        return web.json_response(
            {"meetings": await self._meetings(owner), "timezone": self._summary_timezone},
            headers={"Cache-Control": "no-store"},
        )

    @staticmethod
    def _meeting_id(request: web.Request) -> SessionId:
        try:
            return SessionId(UUID(request.match_info["id"]))
        except ValueError:
            raise web.HTTPNotFound() from None

    async def _http_cancel_meeting(self, request: web.Request) -> web.Response:
        owner = await self._owner(request)
        assert self._cancel_meeting is not None
        if not await self._cancel_meeting(owner, self._meeting_id(request)):
            raise web.HTTPNotFound()
        return web.json_response({"canceled": True}, headers={"Cache-Control": "no-store"})

    async def _http_meeting_reminder(self, request: web.Request) -> web.Response:
        owner = await self._owner(request)
        session = self._meeting_id(request)
        body = await self._json(request)
        enabled = body.get("enabled")
        if not isinstance(enabled, bool) or len(body) != 1:
            raise web.HTTPBadRequest()
        assert self._set_meeting_reminder is not None
        result = await self._set_meeting_reminder(owner, session, enabled)
        if result is None:
            raise web.HTTPNotFound()
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    async def _http_active(self, request: web.Request) -> web.Response:
        owner = await self._owner(request)
        return web.json_response(await self.active(owner))

    async def _http_publish(self, request: web.Request) -> web.Response:
        owner = await self._owner(request)
        params = await self._json(request)
        assert self._platform_signer is not None
        try:
            if (await self._store.mandate_key_policy(owner)).required:
                raise SigningRejected("signing_required")
            if "body" not in params or "expected_mandate_id" not in params:
                raise SigningRejected("invalid_mandate")
            active = await self._active_for_preview(owner, params)
            draft = await self._draft(owner, {"body": params["body"]}, active)
            signature = self._platform_signer.sign(attestation_bytes(draft.mandate))
            published = await self._store.publish_platform(
                owner, draft, active.version if active else None, signature
            )
        except SigningRejected as error:
            return web.json_response({"error": error.reason}, status=409)
        return web.json_response({"mandate_id": str(published.id)})

    @staticmethod
    async def _json(request: web.Request) -> dict[str, Any]:
        try:
            body = await request.json()
        except ValueError:
            raise web.HTTPBadRequest() from None
        if not isinstance(body, dict):
            raise web.HTTPBadRequest()
        return body

    async def _http_challenge(self, request: web.Request) -> web.Response:
        owner = await self._owner(request)
        body = await self._json(request)
        try:
            challenge = await self.create_challenge(
                owner, str(body.get("purpose", "")), body.get("params") or {}
            )
        except SigningRejected as error:
            return web.json_response({"error": error.reason}, status=409)
        return web.json_response(
            {
                "id": challenge.id,
                "purpose": challenge.purpose,
                "bytes_to_sign": b64(challenge.bytes_to_sign),
                "expires_at": challenge.expires_at.isoformat(),
            }
        )

    async def _http_signature(self, request: web.Request) -> web.Response:
        owner = await self._owner(request)
        body = await self._json(request)
        try:
            result = await self.confirm(
                owner, request.match_info["id"], unb64(str(body.get("signature", "")))
            )
        except SigningRejected as error:
            return web.json_response({"error": error.reason}, status=409)
        return web.json_response(_jsonable(result))


def _jsonable(value: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: str(item) if isinstance(item, UUID | bytes) else item for key, item in value.items()
    }
