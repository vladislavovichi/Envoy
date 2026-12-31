import { Fragment, useState, type ReactNode } from "react";
import type { Meeting } from "./api";
import type { iconPaths } from "./icons";
import { CopyText } from "./copy-text";
import { downloadMeeting } from "./meeting-file";
import { Icon, Button } from "./ui";
import { t } from "./locale";
import { day, dateLabel, meetingTimes, time } from "./meeting-dates";
import { dayChoices } from "./schedule";
import { webApp } from "./telegram";

type IconName = keyof typeof iconPaths;
type Feedback = { text: string; error: boolean };
type ReminderStatus = Feedback | "pending";
type CancelMeeting = (event: Meeting, opener: HTMLButtonElement) => void;

function Fact({ label, symbol, children }: { label: string; symbol: IconName; children: ReactNode }) {
  return (
    <div className="meeting-fact">
      <dt><span className="meeting-fact-icon" aria-hidden="true"><Icon name={symbol} size={17} /></span>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

function TelegramContact({ username }: { username: string }) {
  const url = `https://t.me/${encodeURIComponent(username)}`;
  return (
    <a href={url} onClick={click => {
      const app = webApp();
      if (app?.openTelegramLink) {
        click.preventDefault();
        app.openTelegramLink(url);
      }
    }}>@{username}</a>
  );
}

interface MeetingCardProps {
  event: Meeting;
  zone: string;
  now: Date;
  featured: boolean;
  cancel: CancelMeeting;
  reminderStatus: ReminderStatus | undefined;
  toggleReminder: (event: Meeting) => Promise<void>;
}

function MeetingCard({ event, zone, now, featured, cancel, reminderStatus, toggleReminder }: MeetingCardProps) {
  const [expanded, setExpanded] = useState(false);
  const title = event.title || event.place || t("meetings.default_title");
  const Heading = featured ? "h2" : "h3";
  const minutes = Math.ceil((Date.parse(event.start) - now.getTime()) / 60000);
  const countdown = minutes > 0 && minutes <= 60 ? t("meetings.soon", { minutes })
    : minutes <= 0 && event.end && Date.parse(event.end) > now.getTime() ? t("meetings.live") : "";
  const start = <time dateTime={event.start}>{time(event.start, zone)}</time>;
  const [dateContext, exactDate] = dateLabel(event.start, zone, now);
  const duration = event.end ? t("meetings.duration", {
    minutes: Math.round((Date.parse(event.end) - Date.parse(event.start)) / 60000),
  }) : "";
  const detailId = `meeting-details-${event.id}`;
  const busy = reminderStatus === "pending";
  const feedback = busy ? undefined : reminderStatus;
  const reminder = event.reminder
    ? `${day(event.reminder, zone)} · ${time(event.reminder, zone)}`
    : t(event.reminder_available ? "meetings.disabled" : "meetings.unavailable");
  const reminderTitle = event.reminder
    ? t("meetings.reminder_at", { time: reminder })
    : t(event.reminder_available ? "meetings.reminder_off" : "meetings.no_reminder");

  return (
    <article className={featured ? "hero" : "meeting-card"}>
      <div className="meeting-row">
        {featured ? <div className="hero-stamp">
          {start}
          <div className="hero-date"><span>{dateContext}</span><span>{exactDate}</span></div>
        </div> : <div className="meeting-clock">{start}</div>}
        <div className="meeting-copy">
          <Heading>{title}</Heading>
          <p className="meeting-meta">
            {countdown && <strong className="live-time">{countdown}</strong>}
            {event.first_name && <span className="meeting-place"><Icon name="person" size={14} />{event.first_name}</span>}
            {duration && <span>{duration}</span>}
            {event.title && event.place && <span className="meeting-place"><Icon name="pin" size={14} />{event.place}</span>}
          </p>
        </div>
        <div className="meeting-controls">
          <button type="button" className="meeting-control meeting-bell" disabled={!event.reminder_available}
            aria-disabled={busy || undefined}
            aria-label={t("meetings.reminder")} aria-pressed={Boolean(event.reminder)} title={reminderTitle}
            onClick={() => { if (!busy && event.reminder_available) void toggleReminder(event); }}>
            <Icon name="bell" size={20} />
          </button>
          <button type="button" className="meeting-control meeting-expand" aria-controls={detailId}
            aria-label={t(expanded ? "meetings.close_details" : "meetings.details", { title })} aria-expanded={expanded}
            onClick={() => setExpanded(value => !value)}>
            <Icon name="chevron" size={20} />
          </button>
        </div>
      </div>
      <div id={detailId} className="meeting-details" inert={!expanded}>
        <div className="meeting-details-clip">
          <div className="meeting-details-content">
            <dl className="meeting-facts">
              <Fact label={t("meetings.time")} symbol="clock">{meetingTimes(event.start, event.end, zone)}</Fact>
              {event.title && event.place && <Fact label={t("meetings.place")} symbol="pin">{event.place}</Fact>}
              {(event.first_name || event.username) && (
                <Fact label={t("meetings.participant")} symbol="person">
                  {event.first_name && <span>{event.first_name}</span>}
                  {event.username && <TelegramContact username={event.username} />}
                </Fact>
              )}
            </dl>
            <div className="meeting-options">
              <dl className="meeting-facts">
                <Fact label={t("meetings.bot_reminder")} symbol="bell"><span>{reminder}</span></Fact>
              </dl>
              <button type="button" className="secondary error meeting-cancel" aria-haspopup="dialog"
                disabled={busy} onClick={click => cancel(event, click.currentTarget)}>
                <Icon name="calendarCancel" size={19} />{t("meetings.cancel")}
              </button>
            </div>
            <div className="quick-actions">
              <CopyText label={t("meetings.copy")} text={[title, day(event.start, zone),
                meetingTimes(event.start, event.end, zone) + " · " + zone,
                event.title && event.place].filter(Boolean).join("\n")} />
              <Button className="text-button" onClick={() => downloadMeeting(event, title)}>
                <Icon name="calendar" size={17} />{t("meetings.export")}
              </Button>
            </div>
          </div>
        </div>
      </div>
      <p className={feedback?.error ? "feedback meeting-feedback error" : "feedback meeting-feedback"} role="status">
        {busy ? t("meetings.busy") : feedback?.text}
      </p>
    </article>
  );
}

interface MeetingAgendaProps {
  empty: string;
  emptyAction?: ReactNode;
  events: Meeting[];
  zone: string;
  now: Date;
  cancel: CancelMeeting;
  setReminder: (event: Meeting) => Promise<Feedback>;
}

export function MeetingAgenda({ empty, emptyAction, events, zone, now, cancel, setReminder }: MeetingAgendaProps) {
  const [reminders, setReminders] = useState<Map<string, ReminderStatus>>(() => new Map());
  const [first, ...rest] = events;
  if (!first) return (
    <div className="agenda-empty">
      <svg aria-hidden="true" width="172" height="104" viewBox="0 0 172 104" fill="none" stroke="currentColor"
        strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <path d="M8 70C-4 35 48 73 36 36S137 3 163 45" strokeDasharray="2 6" opacity=".45" />
        <path d="M147 40v10m-5-5h10M26 21v8m-4-4h8" />
        <g transform="rotate(-9 83 52)">
          <rect x="45" y="18" width="76" height="70" rx="13" fill="var(--tint)" />
          <path d="M45 39h76M64 11v15m38-15v15" strokeWidth="4" />
          <path d="M63 54h1m17 0h1m17 0h1M63 71h1m17 0h1" strokeWidth="7" />
        </g>
        <circle cx="119" cy="72" r="22" fill="currentColor" />
        <path d="M119 59v13l9 5" stroke="var(--primary-ink)" strokeWidth="3" />
      </svg>
      <p>{empty}</p>
      {emptyAction}
    </div>
  );

  async function toggleReminder(event: Meeting): Promise<void> {
    setReminders(previous => new Map(previous).set(event.id, "pending"));
    const feedback = await setReminder(event);
    setReminders(previous => new Map(previous).set(event.id, feedback));
  }

  const featuredDay = dayChoices(zone, new Date(first.start))[0];
  const groups: { day: string; first: Meeting; events: Meeting[] }[] = [];
  for (const event of rest) {
    const day = dayChoices(zone, new Date(event.start))[0];
    const group = groups.at(-1);
    if (group?.day === day) group.events.push(event);
    else groups.push({ day, first: event, events: [event] });
  }

  function card(event: Meeting, featured = false) {
    return <MeetingCard key={event.id} event={event} featured={featured} zone={zone} now={now}
      cancel={cancel} toggleReminder={toggleReminder} reminderStatus={reminders.get(event.id)} />;
  }

  return (
    <>
      {card(first, true)}
      {groups.length > 0 && (
        <div className="agenda-list">
          {groups.map(group => {
            const [label, date] = dateLabel(group.first.start, zone, now);
            return (
              <Fragment key={group.first.id}>
                <h2 className={group.day === featuredDay ? "agenda-same-day" : undefined}>{label}<small>{date}</small></h2>
                <div className="agenda-group">{group.events.map(event => card(event))}</div>
              </Fragment>
            );
          })}
        </div>
      )}
    </>
  );
}
