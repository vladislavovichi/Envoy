from envoy.app.personal_plan import PersonalPlan
from envoy.app.renderer import REPLY_PERMISSION, RenderedCard
from envoy.domain.telegram import InlineButton

_HOME = InlineButton("В кабинет", "personal:home")
_MEETINGS = InlineButton("Встречи", "personal:meetings", "primary")
_SETTINGS = InlineButton("Настройки", "personal:settings")
_SETUP = InlineButton("Подключение", "personal:setup", "primary")
_CHECK = InlineButton("Проверить подключение", "personal:home", "primary")


def personal_card(
    action: str | None,
    plan: PersonalPlan,
    *,
    connected: bool,
    can_reply: bool,
    has_preferences: bool,
) -> RenderedCard:
    if action == "personal:setup":
        return RenderedCard(
            "Подключение Envoy\n\n"
            "Откройте настройки Telegram → Telegram для бизнеса → Чат-боты.\n\n"
            "Добавьте Envoy, выберите чаты и разрешите боту отвечать от вашего имени. "
            "Затем проверьте подключение здесь.\n\n"
            "Envoy читает сообщения в выбранных чатах, чтобы согласовать встречу.",
            ((_CHECK,), (_SETTINGS,)),
        )

    if action == "personal:settings":
        status = (
            "Envoy может отвечать в выбранных чатах."
            if can_reply
            else (
                REPLY_PERMISSION if connected else "Envoy пока не подключён к Telegram для бизнеса."
            )
        )
        return RenderedCard(
            f"Настройки\n\n{status}\n\nОдновременных встреч — до {plan.active_meetings}",
            ((_SETUP,), (_HOME,)),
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
