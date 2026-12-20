from envoy.app.admin_invites import ADMIN_INVITE_ACTION
from envoy.app.personal_plan import SUBSCRIPTION_PRICE, PersonalPlan, Subscription
from envoy.app.renderer import REPLY_PERMISSION, RenderedCard
from envoy.domain.telegram import InlineButton
from envoy.locale import tr

_HOME = InlineButton(tr("cabinet.home"), "personal:home")
_MEETINGS = InlineButton(tr("meeting.list"), "personal:meetings", "primary")
_SETTINGS = InlineButton(tr("cabinet.settings"), "personal:settings")
_SUBSCRIPTION = InlineButton(tr("cabinet.subscription"), "personal:subscription")
_PAY = InlineButton(tr("cabinet.test_pay", price=SUBSCRIPTION_PRICE), "personal:pay", "primary")
_SETUP = InlineButton(tr("cabinet.setup"), "personal:setup", "primary")
_CHECK = InlineButton(tr("cabinet.check"), "personal:home", "primary")
_ADMIN_INVITE = InlineButton(tr("cabinet.invite"), ADMIN_INVITE_ACTION)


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
            return RenderedCard(tr("cabinet.subscription_admin"), ((_SETTINGS,), (_HOME,)))
        if subscribed and subscription is None:
            return RenderedCard(tr("cabinet.subscription_granted"), ((_HOME,),))
        balance = subscription.balance if subscription is not None else 0
        expires = subscription.expires_at if subscription is not None else None
        if subscribed and expires is not None:
            confirmation = (
                tr("cabinet.payment_confirmation", price=SUBSCRIPTION_PRICE) if paid else ""
            )
            return RenderedCard(
                tr(
                    "cabinet.subscription_active",
                    expires=expires,
                    confirmation=confirmation,
                    balance=balance,
                ),
                ((_HOME,),),
            )
        return RenderedCard(
            tr("cabinet.subscription_offer", price=SUBSCRIPTION_PRICE, balance=balance),
            ((_PAY,),),
        )
    if action == "personal:setup":
        return RenderedCard(
            tr("cabinet.setup_instructions"),
            ((_CHECK,), (_SETTINGS,)),
        )

    if action == ADMIN_INVITE_ACTION and admin_invite is not None:
        return RenderedCard(
            tr("cabinet.invite_instructions", admin_invite=admin_invite),
            ((_SETTINGS,), (_HOME,)),
        )

    if action in ("personal:settings", ADMIN_INVITE_ACTION):
        status = (
            tr("cabinet.connected")
            if can_reply
            else (REPLY_PERMISSION if connected else tr("cabinet.disconnected"))
        )
        buttons = [(_SETUP,)]
        if calendar_url is not None:
            buttons.append((InlineButton(tr("cabinet.calendar"), web_app_url=calendar_url),))
        if subscription is not None or administrator:
            buttons.append((_SUBSCRIPTION,))
        if administrator:
            if admin_url is not None:
                buttons.append((InlineButton(tr("cabinet.admin"), web_app_url=admin_url),))
            buttons.append((_ADMIN_INVITE,))
        buttons.append((_HOME,))
        return RenderedCard(
            tr("cabinet.settings_details", status=status, active_meetings=plan.active_meetings),
            tuple(buttons),
        )

    if action == "personal:preferences" and can_reply:
        return RenderedCard(
            tr("cabinet.preferences"),
            ((InlineButton(tr("cabinet.back_to_meetings"), "personal:meetings"),),),
        )

    if action == "personal:meetings" and can_reply:
        label = tr("cabinet.edit_preferences") if has_preferences else tr("cabinet.set_preferences")
        instruction = (
            tr("cabinet.meetings_ready") if has_preferences else tr("cabinet.meetings_setup")
        )
        return RenderedCard(
            tr("cabinet.meetings_details", instruction=instruction),
            ((InlineButton(label, "personal:preferences", "primary"),), (_HOME,)),
        )

    if can_reply:
        next_step = tr("cabinet.home_ready") if has_preferences else tr("cabinet.home_setup")
        return RenderedCard(
            tr("cabinet.home_connected", next_step=next_step),
            ((_MEETINGS,), (_SETTINGS,)),
        )

    if connected:
        return RenderedCard(
            tr("cabinet.home_permission", reply_permission=REPLY_PERMISSION),
            ((_SETUP,), (_SETTINGS,)),
        )

    introduction = (
        tr("cabinet.home_missing") if action == "personal:home" else tr("cabinet.home_intro")
    )
    return RenderedCard(
        tr("cabinet.home_details", introduction=introduction),
        ((InlineButton(tr("cabinet.connect"), "personal:setup", "primary"),), (_SETTINGS,)),
    )
