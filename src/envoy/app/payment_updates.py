import structlog

from envoy.app.deposit_flow import DepositFlow
from envoy.domain.telegram import MessageUpdate, PaymentUpdate, PreCheckoutUpdate
from envoy.payments.ports import GIFT_WARNING
from envoy.payments.stars import PreCheckout, StarsProvider
from envoy.payments.stars_api import StarsApi, StarsRejected, StarsUnavailable
from envoy.telegram.ports import MessageSender, SendRejected

logger = structlog.get_logger()

CHECKOUT_REFUSED = "Этот счёт больше не действует. Если Stars списаны, напишите /paysupport."
RULES = (
    "Залог — это оплата услуги бронирования. Его удерживает платформа Envoy, не Telegram. "
    "Если договорённость выполнена и это подтвердила вторая сторона, залог возвращается "
    "полностью. Он также возвращается, если сделка отменена до закрепления или если никто "
    "не открыл спор до окончания срока удержания. "
    f"{GIFT_WARNING} Сумма вашего сорванного залога остаётся у платформы."
)
SUPPORT = (
    "Поддержка по платежам. Напишите оператору этого бота: номер сделки и дату оплаты. "
    "Возврат Stars выполняется через Telegram на тот же аккаунт. Поддержка Telegram и "
    "@BotSupport по покупкам в этом боте не отвечают.\n\n" + RULES
)
COMMANDS = {"/paysupport": SUPPORT, "/terms": RULES}


class PaymentUpdates:
    def __init__(
        self,
        deposits: DepositFlow,
        provider: StarsProvider,
        api: StarsApi,
        sender: MessageSender,
    ) -> None:
        self._deposits = deposits
        self._provider = provider
        self._api = api
        self._sender = sender

    async def on_pre_checkout(self, update: PreCheckoutUpdate) -> None:
        query = PreCheckout(update.user_id, update.currency, update.amount, update.payload)
        approved = await self._provider.matches(query) and await self._deposits.payable(
            update.payload
        )
        try:
            await self._api.answer_pre_checkout(
                update.query_id, approved, None if approved else CHECKOUT_REFUSED
            )
        except StarsRejected, StarsUnavailable:
            logger.warning("pre_checkout_answer_failed")

    async def on_payment(self, update: PaymentUpdate) -> None:
        if update.refunded:
            event = await self._provider.record_refund(
                update.payload, update.telegram_charge_id, update.amount, update.received_at
            )
        else:
            event = await self._provider.record_payment(
                update.payload,
                update.user_id,
                update.telegram_charge_id,
                update.amount,
                update.received_at,
            )
        if event is not None:
            await self._deposits.on_payment_event(event)

    async def on_command(self, update: MessageUpdate) -> bool:
        words = (update.text or "").split(maxsplit=1)
        reply = COMMANDS.get(words[0].split("@")[0]) if words else None
        if reply is None or update.is_bot:
            return False
        try:
            await self._sender.send_message(update.chat_id, reply)
        except SendRejected:
            logger.warning("payment_command_reply_failed")
        return True
