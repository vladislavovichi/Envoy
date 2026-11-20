import re
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

ADMIN_INVITE_ACTION = "personal:admin_invite"
ADMIN_INVITE_CODE = re.compile(r"admin_[A-Za-z0-9_-]{32}")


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
        self, admins: bool, query: str, exclude: frozenset[int], after: int
    ) -> list[DirectoryUser]: ...
    async def set_admin(self, user_id: int, enabled: bool) -> bool: ...
    async def has_admin(self, user_id: int) -> bool: ...
    async def issue(self, digest: bytes, expires_at: datetime, issuer: int) -> None: ...
    async def reset_invites(self) -> None: ...
    async def redeem(self, digest: bytes, user_id: int, now: datetime) -> bool: ...


class InMemoryAdminInvites:
    def __init__(self) -> None:
        self._admins: set[int] = set()
        self._invites: dict[bytes, tuple[datetime, int]] = {}
        self._users: dict[int, DirectoryUser] = {}

    async def remember(self, user_id: int, name: str | None, username: str | None) -> None:
        self._users[user_id] = DirectoryUser(user_id, name, username)

    async def users(
        self, admins: bool, query: str, exclude: frozenset[int], after: int
    ) -> list[DirectoryUser]:
        result = []
        for uid in sorted(self._users):
            if uid <= after or uid in exclude or (uid in self._admins) != admins:
                continue
            user = self._users[uid]
            if any(
                query.lower() in v.lower() for v in (str(uid), user.name or "", user.username or "")
            ):
                result.append(user)
                if len(result) > PAGE_SIZE:
                    break
        return result

    async def set_admin(self, user_id: int, enabled: bool) -> bool:
        if user_id not in self._users:
            return False
        if enabled:
            self._admins.add(user_id)
        else:
            self._admins.discard(user_id)
            self._invites = {k: v for k, v in self._invites.items() if v[1] != user_id}
        return True

    async def has_admin(self, user_id: int) -> bool:
        return user_id in self._admins

    async def issue(self, digest: bytes, expires_at: datetime, issuer: int) -> None:
        self._invites[digest] = (expires_at, issuer)

    async def reset_invites(self) -> None:
        self._invites.clear()

    async def redeem(self, digest: bytes, user_id: int, now: datetime) -> bool:
        invite = self._invites.get(digest)
        if invite is None or invite[0] <= now or user_id in self._admins:
            return False
        del self._invites[digest]
        self._users.setdefault(user_id, DirectoryUser(user_id, None, None))
        self._admins.add(user_id)
        return True
