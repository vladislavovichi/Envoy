import { Fragment, useRef, useState, type ReactNode } from "react";
import type { Meeting } from "./api";
import { playGlint } from "./dom";
import { iconPaths } from "./icons";
import { t } from "./locale";
import { day, dateLabel, meetingTimes, time } from "./meeting-dates";
import { dayChoices } from "./schedule";
import { webApp } from "./telegram";

type IconName = keyof typeof iconPaths;
type Feedback = { text: string; error: boolean };
type ReminderStatus = Feedback | "pending";
type CancelMeeting = (event: Meeting, opener: HTMLButtonElement) => void;

function Icon({ name, size }: { name: IconName; size: number }) {
  return (
    <svg viewBox="0 0 24 24" width={size} height={size} fill="none" stroke="currentColor"
      strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={iconPaths[name]} />
    </svg>
  );
}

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
  const surface = useRef<HTMLElement>(null);
  const title = event.title || event.place || t("meetings.default_title");
  const Heading = featured ? "h2" : "h3";
  const start = <time dateTime={event.start}>{time(event.start, zone)}</time>;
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
    <article ref={surface} className={featured ? "hero" : "meeting-card"}>
      <div className="meeting-row">
        <div className="meeting-copy">
          {featured && <><p className="hero-date">{dateLabel(event.start, zone, now).join(", ")}</p>{start}</>}
          <Heading>{title}</Heading>
          <p className="meeting-meta">{!featured && start}{duration && <span>{duration}</span>}</p>
        </div>
        <div className="meeting-controls">
          <button type="button" className="meeting-control meeting-bell" disabled={busy || !event.reminder_available}
            aria-label={t("meetings.reminder")} aria-pressed={Boolean(event.reminder)} title={reminderTitle}
            onClick={() => void toggleReminder(event)}>
            <Icon name="bell" size={20} />
          </button>
          <button type="button" className="meeting-control meeting-expand" aria-controls={detailId}
            aria-label={t("meetings.details", { title })} aria-expanded={expanded}
            onClick={() => {
              setExpanded(!expanded);
              if (!expanded && surface.current) playGlint(surface.current);
            }}>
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
          </div>
        </div>
      </div>
      <p className={feedback?.error ? "feedback meeting-feedback error" : "feedback meeting-feedback"} role="status">
        {feedback?.text}
      </p>
    </article>
  );
}

interface MeetingAgendaProps {
  events: Meeting[];
  zone: string;
  now: Date;
  cancel: CancelMeeting;
  setReminder: (event: Meeting) => Promise<Feedback>;
}

export function MeetingAgenda({ events, zone, now, cancel, setReminder }: MeetingAgendaProps) {
  const [reminders, setReminders] = useState<Map<string, ReminderStatus>>(() => new Map());
  const [first, ...rest] = events;
  if (!first) return <p className="notice agenda-empty">{t("meetings.empty")}</p>;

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
