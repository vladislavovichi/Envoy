import re
from datetime import datetime
from typing import Protocol

ADMIN_INVITE_ACTION = "personal:admin_invite"
ADMIN_INVITE_CODE = re.compile(r"admin_[A-Za-z0-9_-]{32}")


def admin_invite_code(text: str) -> str | None:
    parts = text.split()
    if len(parts) == 2 and parts[0] == "/start" and ADMIN_INVITE_CODE.fullmatch(parts[1]):
        return parts[1]
    return None


class AdminInvites(Protocol):
    async def has_admin(self, user_id: int) -> bool: ...
    async def issue(self, digest: bytes, expires_at: datetime) -> None: ...
    async def redeem(self, digest: bytes, user_id: int, now: datetime) -> bool: ...


class InMemoryAdminInvites:
    def __init__(self) -> None:
        self._admins: set[int] = set()
        self._invites: dict[bytes, datetime] = {}

    async def has_admin(self, user_id: int) -> bool:
        return user_id in self._admins

    async def issue(self, digest: bytes, expires_at: datetime) -> None:
        self._invites[digest] = expires_at

    async def redeem(self, digest: bytes, user_id: int, now: datetime) -> bool:
        expires_at = self._invites.get(digest)
        if expires_at is None or expires_at <= now or user_id in self._admins:
            return False
        del self._invites[digest]
        self._admins.add(user_id)
        return True
