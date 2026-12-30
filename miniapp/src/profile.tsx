import { Fragment, useLayoutEffect, useRef, useState } from "react";
import type { ApiClient } from "./api";
import { CopyText } from "./copy-text";
import { CalendarSettings } from "./calendar";
import { dateLocale, interpolate, t } from "./locale";
import { explain, formatDate } from "./messages";
import type { TelegramWebApp } from "./telegram";
import { Button, Disclosure, Icon } from "./ui";

const DAY = new Intl.DateTimeFormat(dateLocale, { dateStyle: "long" });

export function Profile({ api, user, active }: {
  api: ApiClient; user: NonNullable<TelegramWebApp["initDataUnsafe"]>["user"]; active: boolean;
}) {
  function command(text: string) {
    return <CopyText command text={text} label={t("app.copy_command", { command: text })} />;
  }
  const name = [user?.first_name, user?.last_name].filter(Boolean).join(" ");
  const initials = [user?.first_name, user?.last_name].map(part => Array.from(part?.trim() ?? "")[0]).join("").toUpperCase();
  const [calendarOpened, setCalendarOpened] = useState(false);
  const [subscriptionOpened, setSubscriptionOpened] = useState(false);
  const [subscription, setSubscription] = useState<Awaited<ReturnType<ApiClient["subscription"]>>>();
  const [error, setError] = useState("");
  const [loading, setLoading] = useState<"check" | "payment">();
  const inFlight = useRef(false);
  const restoreFocus = useRef(false);
  const subscriptionSection = useRef<HTMLDetailsElement>(null);
  const payButton = useRef<HTMLButtonElement>(null);
  const state = subscription;
  const payable = state && !state.included && !state.active;
  const status = !state ? (loading || !error ? t("app.checking_subscription") : "") : state.included || (state.active && !state.expires_at)
    ? t("app.access_active") : state.active && state.expires_at
      ? t("app.subscription_active", { date: formatDate(state.expires_at, DAY) })
      : t("app.subscription_price", { price: state.price });

  useLayoutEffect(() => {
    if (!restoreFocus.current) return;
    restoreFocus.current = false;
    subscriptionSection.current?.querySelector("summary")?.focus({ preventScroll: true });
  }, [subscription]);

  async function loadSubscription(activate = false) {
    if (inFlight.current) return;
    inFlight.current = true;
    setLoading(activate ? "payment" : "check");
    try {
      const result = await (activate ? api.paySubscription() : api.subscription());
      restoreFocus.current = activate && (result.included || result.active) && document.activeElement === payButton.current;
      setSubscription(result);
      setError("");
    }
    catch (failure) { setError(explain(failure)); }
    finally { inFlight.current = false; setLoading(undefined); }
  }

  return <section className="content profile-panel" hidden={!active}>
    <h1 className="page-header">{t("app.profile")}</h1>
    <div className="profile-layout">
      <div className="profile-identity">
        <span className="profile-avatar" aria-hidden="true">{initials || <Icon name="person" size={24} />}</span>
        <div><h2>{name || t("common.telegram_user")}</h2>{user?.username && <p className="muted">@{user.username}</p>}</div>
      </div>
      <div className="profile-menu">
        <Disclosure title={<><Icon name="route" />{t("app.business_title")}</>}>
          <div className="disclosure-content">
            <p>{t("app.business_setup")}</p>
            <p>{interpolate("app.business_steps", {
              manage: <strong>{t("app.business_manage")}</strong>,
              start: <strong>{t("app.business_start")}</strong>,
              stop: <strong>{t("app.business_stop")}</strong>,
            }).map((part, index) => <Fragment key={index}>{part}</Fragment>)}</p>
            <p>{t("app.quick_commands")}</p>
            <div className="command-row"><span>{t("app.start_command")}</span>{command("/envoy")}</div>
            <div className="command-row"><span>{t("app.stop_command")}</span>{command("/stop")}</div>
          </div>
        </Disclosure>
        <Disclosure ref={subscriptionSection} title={<><Icon name="shield" />{t("app.subscription")}</>} onToggle={event => {
          if (!event.currentTarget.open || subscriptionOpened) return;
          setSubscriptionOpened(true);
          void loadSubscription();
        }}>
          <div className="disclosure-content">
            <p role="status" hidden={!status}>{status}</p>
            {payable && <Button ref={payButton} className="primary" aria-disabled={Boolean(loading)} onClick={() => void loadSubscription(true)}>
              {t("app.test_payment_amount", { price: state.price })}
            </Button>}
            <p className={loading === "payment" ? "feedback" : !loading && error ? "feedback error" : "visually-hidden"} role="status">
              {loading === "payment" ? t("app.processing_payment") : !loading ? error : ""}
            </p>
            <Button hidden={!error || Boolean(payable)} aria-disabled={Boolean(loading)}
              onClick={() => void loadSubscription()}>{t("common.retry")}</Button>
          </div>
        </Disclosure>
        <Disclosure title={<><Icon name="calendar" />{t("common.calendar")}</>} onToggle={event => {
          if (event.currentTarget.open) setCalendarOpened(true);
        }}>
          <div className="disclosure-content">{calendarOpened && <CalendarSettings api={api} />}</div>
        </Disclosure>
      </div>
    </div>
  </section>;
}
