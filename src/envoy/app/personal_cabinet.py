from envoy.app.admin_invites import ADMIN_INVITE_ACTION
from envoy.app.personal_plan import SUBSCRIPTION_PRICE, PersonalPlan, Subscription
from envoy.app.renderer import REPLY_PERMISSION, RenderedCard
from envoy.domain.telegram import InlineButton

_HOME = InlineButton("В кабинет", "personal:home")
_MEETINGS = InlineButton("Встречи", "personal:meetings", "primary")
_SETTINGS = InlineButton("Настройки", "personal:settings")
_SUBSCRIPTION = InlineButton("Подписка", "personal:subscription")
_PAY = InlineButton(f"Оплатить · {SUBSCRIPTION_PRICE} ₽", "personal:pay", "primary")
_SETUP = InlineButton("Подключение", "personal:setup", "primary")
_CHECK = InlineButton("Проверить подключение", "personal:home", "primary")
_ADMIN_INVITE = InlineButton("Админ-приглашение", ADMIN_INVITE_ACTION)


def personal_card(
    action: str | None,
    plan: PersonalPlan,
    *,
    connected: bool,
    can_reply: bool,
    has_preferences: bool,
    subscription: Subscription | None = None,
    administrator: bool = False,
    subscribed: bool = True,
    paid: bool = False,
    calendar_url: str | None = None,
    admin_url: str | None = None,
    admin_invite: str | None = None,
) -> RenderedCard:
    if action in ("personal:subscription", "personal:pay") or not subscribed:
        if administrator:
            return RenderedCard("Подписка\n\nДоступ администратора", ((_SETTINGS,), (_HOME,)))
        if subscribed and subscription is None:
            return RenderedCard("Доступ к Envoy выдан администратором.", ((_HOME,),))
        balance = subscription.balance if subscription is not None else 0
        expires = subscription.expires_at if subscription is not None else None
        if subscribed and expires is not None:
            confirmation = (
                f"Тестовое пополнение и оплата · {SUBSCRIPTION_PRICE} ₽\n" if paid else ""
            )
            return RenderedCard(
                f"Подписка\n\nПодписка активна до {expires:%d.%m.%Y}\n"
                f"{confirmation}Баланс — {balance} ₽",
                ((_HOME,),),
            )
        return RenderedCard(
            f"Подписка Envoy\n\n{SUBSCRIPTION_PRICE} ₽ в месяц за доступ к функциям бота.\n"
            f"Баланс — {balance} ₽\n\nОплата тестовая. Кнопка начислит {SUBSCRIPTION_PRICE} ₽ "
            "на баланс и сразу оплатит месяц подписки.",
            ((_PAY,),),
        )
    if action == "personal:setup":
        return RenderedCard(
            "Подключение Envoy\n\n"
            "Откройте настройки Telegram → Telegram для бизнеса → Чат-боты.\n\n"
            "Добавьте Envoy, выберите чаты и разрешите боту отвечать от вашего имени. "
            "Затем проверьте подключение здесь.\n\n"
            "Envoy читает сообщения в выбранных чатах, чтобы согласовать встречу.",
            ((_CHECK,), (_SETTINGS,)),
        )

    if action == ADMIN_INVITE_ACTION and admin_invite is not None:
        return RenderedCard(
            "Админ-приглашение\n\n"
            "Передайте команду будущему администратору. Её нужно отправить в личном чате с Envoy."
            f" Код действует 24 часа и сработает один раз.\n\n/start {admin_invite}",
            ((_SETTINGS,), (_HOME,)),
        )

    if action in ("personal:settings", ADMIN_INVITE_ACTION):
        status = (
            "Envoy может отвечать в выбранных чатах."
            if can_reply
            else (
                REPLY_PERMISSION if connected else "Envoy пока не подключён к Telegram для бизнеса."
            )
        )
        buttons = [(_SETUP,)]
        if calendar_url is not None:
            buttons.append((InlineButton("Яндекс Календарь", web_app_url=calendar_url),))
        if subscription is not None or administrator:
            buttons.append((_SUBSCRIPTION,))
        if administrator:
            if admin_url is not None:
                buttons.append((InlineButton("Админ-панель", web_app_url=admin_url),))
            buttons.append((_ADMIN_INVITE,))
        buttons.append((_HOME,))
        return RenderedCard(
            f"Настройки\n\n{status}\n\nОдновременных встреч — до {plan.active_meetings}",
            tuple(buttons),
        )

    if action == "personal:preferences" and can_reply:
        return RenderedCard(
            "Условия встречи\n\n"
            "Напишите, когда и где вам удобно встретиться. Я соберу варианты в карточку, "
            "и вы сможете проверить её перед сохранением.\n\n"
            "Например, завтра в 18:00 или 19:00 в кафе «Север».",
            ((InlineButton("К встречам", "personal:meetings"),),),
        )

    if action == "personal:meetings" and can_reply:
        label = "Изменить время и место" if has_preferences else "Задать время и место"
        instruction = (
            "Условия сохранены. Отправьте /envoy в чате с собеседником, "
            "и я начну договариваться о встрече."
            if has_preferences
            else "Задайте удобное время и место. Затем отправьте /envoy в чате с собеседником."
        )
        return RenderedCard(
            f"Встречи\n\n{instruction}\n\n"
            "Чтобы остановить переговоры, отправьте /stop в том же чате.",
            ((InlineButton(label, "personal:preferences", "primary"),), (_HOME,)),
        )

    if can_reply:
        next_step = (
            "Условия сохранены. Чтобы начать переговоры, отправьте /envoy в чате с собеседником."
            if has_preferences
            else "Начните с удобного времени и места. Их можно задать в разделе «Встречи»."
        )
        return RenderedCard(
            f"Личный кабинет\n\nEnvoy подключён. {next_step}",
            ((_MEETINGS,), (_SETTINGS,)),
        )

    if connected:
        return RenderedCard(
            f"Личный кабинет\n\n{REPLY_PERMISSION}",
            ((_SETUP,), (_SETTINGS,)),
        )

    introduction = (
        "Подключение пока не найдено. Проверьте, что Envoy добавлен в разделе «Чат-боты»."
        if action == "personal:home"
        else "Envoy согласует удобное время и место с собеседником и пришлёт итог сюда."
    )
    return RenderedCard(
        f"Личный кабинет\n\n{introduction}",
        ((InlineButton("Подключить Envoy", "personal:setup", "primary"),), (_SETTINGS,)),
    )
