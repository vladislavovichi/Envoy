from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

type Direction = Literal["incoming", "outgoing"]


class StarsRejected(Exception):
    def __init__(self, description: str = "") -> None:
        self.description = description
        super().__init__("Telegram rejected the Stars request")


class StarsUnavailable(Exception):
    pass


@dataclass(frozen=True)
class StarTransaction:
    id: str
    amount: int
    direction: Direction
    kind: str
    user_id: int
    at: datetime
    payload: str | None = None
    gift_id: str | None = None


@dataclass(frozen=True)
class Gift:
    id: str
    star_count: int
    is_premium: bool = False
    remaining_count: int | None = None
    personal_remaining_count: int | None = None


class StarsApi(Protocol):
    async def send_invoice(
        self, chat_id: int, title: str, description: str, payload: str, amount: int
    ) -> None: ...
    async def answer_pre_checkout(
        self, query_id: str, ok: bool, error_message: str | None = None
    ) -> None: ...
    async def refund_star_payment(self, user_id: int, telegram_charge_id: str) -> None: ...
    async def star_transactions(self, offset: int, limit: int) -> list[StarTransaction]: ...
    async def available_gifts(self) -> list[Gift]: ...
    async def send_gift(self, user_id: int, gift_id: str, text: str) -> None: ...
