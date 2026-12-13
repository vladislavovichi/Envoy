import re
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from typing import Literal, Protocol

type AccessRole = Literal["user", "admin"]

ADMIN_INVITE_ACTION = "personal:admin_invite"
ADMIN_INVITE_CODE = re.compile(r"(?:admin_|adminTo_|userTo_)[A-Za-z0-9_-]{32}")
USERNAME = re.compile(r"[a-zA-Z][a-zA-Z0-9_]{0,31}")


def invite_digest(code: str, username: str | None) -> bytes:
    if code.startswith(("adminTo_", "userTo_")):
        code = f"{code}:{(username or '').lower()}"
    return sha256(code.encode()).digest()


def admin_invite_code(text: str) -> str | None:
    parts = text.split()
    if len(parts) == 2 and parts[0] == "/start" and ADMIN_INVITE_CODE.fullmatch(parts[1]):
        return parts[1]
    return None


PAGE_SIZE = 30


@dataclass(frozen=True)
class DirectoryUser:
    user_id: int
    name: str | None
    username: str | None


class AdminInvites(Protocol):
    async def remember(self, user_id: int, name: str | None, username: str | None) -> None: ...
    async def users(
        self,
        granted: bool,
        query: str,
        exclude: frozenset[int],
        after: int,
        *,
        role: AccessRole = "admin",
    ) -> list[DirectoryUser]: ...
    async def set_access(self, user_id: int, enabled: bool, *, role: AccessRole) -> bool: ...
    async def has_admin(self, user_id: int) -> bool: ...
    async def has_app_access(self, user_id: int) -> bool: ...
    async def issue(self, digest: bytes, expires_at: datetime, issuer: int) -> None: ...
    async def reset_invites(self) -> None: ...
    async def redeem(
        self, digest: bytes, user_id: int, now: datetime, *, role: AccessRole = "admin"
    ) -> bool: ...


class InMemoryAdminInvites:
    def __init__(self) -> None:
        self._admins: set[int] = set()
        self._members: set[int] = set()
        self._invites: dict[bytes, tuple[datetime, int]] = {}
        self._users: dict[int, DirectoryUser] = {}

    async def remember(self, user_id: int, name: str | None, username: str | None) -> None:
        self._users[user_id] = DirectoryUser(user_id, name, username)

    async def users(
        self,
        granted: bool,
        query: str,
        exclude: frozenset[int],
        after: int,
        *,
        role: AccessRole = "admin",
    ) -> list[DirectoryUser]:
        assigned = self._members if role == "user" else self._admins
        result = []
        for uid in sorted(self._users):
            if uid <= after or uid in exclude or (uid in assigned) != granted:
                continue
            user = self._users[uid]
            if any(
                query.lower() in v.lower() for v in (str(uid), user.name or "", user.username or "")
            ):
                result.append(user)
                if len(result) > PAGE_SIZE:
                    break
        return result

    async def set_access(self, user_id: int, enabled: bool, *, role: AccessRole) -> bool:
        if user_id not in self._users:
            return False
        if role == "user":
            if enabled:
                self._members.add(user_id)
            else:
                self._members.discard(user_id)
        elif enabled:
            self._admins.add(user_id)
        else:
            self._admins.discard(user_id)
            self._invites = {k: v for k, v in self._invites.items() if v[1] != user_id}
        return True

    async def has_admin(self, user_id: int) -> bool:
        return user_id in self._admins

    async def has_app_access(self, user_id: int) -> bool:
        return user_id in self._members

    async def issue(self, digest: bytes, expires_at: datetime, issuer: int) -> None:
        self._invites[digest] = (expires_at, issuer)

    async def reset_invites(self) -> None:
        self._invites.clear()

    async def redeem(
        self, digest: bytes, user_id: int, now: datetime, *, role: AccessRole = "admin"
    ) -> bool:
        assigned = self._members if role == "user" else self._admins
        invite = self._invites.get(digest)
        if invite is None or invite[0] <= now or user_id in assigned:
            return False
        del self._invites[digest]
        self._users.setdefault(user_id, DirectoryUser(user_id, None, None))
        assigned.add(user_id)
        return True
