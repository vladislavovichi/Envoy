import { t } from "./locale";
import mandateSchema from "./generated/mandate.schema.json";

type Body = Record<string, unknown>;
type Guard<T> = (value: unknown) => value is T;

export class InvalidApiResponse extends Error {
  constructor(field: string) {
    super(t("app.invalid_response", { field }));
  }
}

export const object: Guard<Body> = (value): value is Body =>
  value !== null && typeof value === "object" && !Array.isArray(value);
const string: Guard<string> = (value): value is string => typeof value === "string";
const boolean: Guard<boolean> = (value): value is boolean => typeof value === "boolean";
const number: Guard<number> = (value): value is number =>
  typeof value === "number" && Number.isFinite(value);
const integer: Guard<number> = (value): value is number => number(value) && Number.isSafeInteger(value);
const date: Guard<string> = (value): value is string => string(value) && Number.isFinite(Date.parse(value));
const timezone: Guard<string> = (value): value is string => {
  if (!string(value) || !value) return false;
  try {
    new Intl.DateTimeFormat("en", { timeZone: value });
    return true;
  } catch {
    return false;
  }
};
const optional = <T>(guard: Guard<T>): Guard<T | undefined> =>
  (value): value is T | undefined => value === undefined || guard(value);
const nullable = <T>(guard: Guard<T>): Guard<T | null> =>
  (value): value is T | null => value === null || guard(value);
const array = <T>(guard: Guard<T>): Guard<T[]> =>
  (value): value is T[] => Array.isArray(value) && value.every(guard);

type OptionalFields<T> = {
  [K in keyof T as undefined extends T[K] ? K : never]?: Exclude<T[K], undefined>;
};
type Parsed<T> = OptionalFields<T> & {
  [K in keyof T as undefined extends T[K] ? never : K]: T[K];
};

function shape<T extends Body>(fields: { [K in keyof T]: Guard<T[K]> }): Guard<Parsed<T>> {
  const entries = Object.entries<Guard<unknown>>(fields);
  return (value): value is Parsed<T> => object(value) && entries.every(([key, guard]) => guard(value[key]));
}

const requiredMandateFields = shape({
  template: (value): value is string => string(value) && mandateSchema.properties.template.enum.includes(value),
  issues: array(shape({ id: string, kind: string })),
  utility: shape({ weights: object, value_functions: object }),
  reservation: shape({ minimum_utility: number }),
  strategy: shape({ kind: string }),
  limits: shape({ max_rounds: integer }),
  escalation: object,
});
const placeIssue = shape({ choices: array(string) });
const timeIssue = shape({ choices: array(date), ends: optional(array(nullable(date))) });
const points = shape({ points: array((value): value is [number, number] =>
  Array.isArray(value) && value.length === 2 && value.every(number)) });
const editableMeeting = shape({
  issues: array(object),
  utility: shape({
    weights: shape({ time: number, place: number }),
    value_functions: shape({ time: points, place: points }),
  }),
  hard_constraints: optional(array(shape({ kind: string }))),
  reservation: shape({ minimum_utility: number }),
  limits: shape({ max_rounds: integer }),
  escalation: shape({ always: optional(array(string)) }),
  privacy: optional(nullable(shape({ psi_slots: boolean }))),
  deposit: optional(nullable(shape({ provider: string, required: string, amount: integer }))),
  meeting_timezone: optional(nullable(timezone)),
  keep_across_weeks: optional(boolean),
  calendar_schedule: optional(nullable(shape({
    weekdays: array(integer), start_minute: integer, end_minute: integer,
  }))),
});

const mandateBody: Guard<Body> = (value): value is Body => {
  if (!requiredMandateFields(value) || value.issues.length === 0) return false;
  if (value.template !== "meeting") return true;
  if (!editableMeeting(value)) return false;
  const time = value.issues.find(item => item.id === "time");
  const place = value.issues.find(item => item.id === "place");
  return timeIssue(time) && placeIssue(place) && time.choices.length > 0 && place.choices.length > 0
    && (time.ends === undefined || time.ends.length === time.choices.length);
};

const meeting = shape({
  id: string, title: optional(string), start: date, end: nullable(date), place: nullable(string),
  chat_id: integer, username: optional(string), first_name: optional(string),
  reminder: nullable(date), reminder_available: boolean,
});

function response<T extends Body>(name: string, fields: { [K in keyof T]: Guard<T[K]> }) {
  const guard = shape(fields);
  return (value: unknown): Parsed<T> => {
    if (guard(value)) return value;
    const field = object(value) && Object.entries<Guard<unknown>>(fields)
      .find(([key, valid]) => !valid(value[key]))?.[0];
    throw new InvalidApiResponse(field ? name + "." + field : name);
  };
}

const parseActive = response("mandates/active", {
  enrolled: boolean,
  mandate_key_required: optional(boolean),
  owner_key: optional(nullable(string)),
  recovery_key: optional(nullable(string)),
  mandate: nullable(shape({
    id: string, version: integer, attestation: string, expires_at: optional(date), body: mandateBody,
  })),
  previous_schedule: optional(nullable(mandateBody)),
  delegation: nullable(shape({ mandate_id: string, version: integer, expires_at: date })),
});

export function activeResponse(value: unknown) {
  const active = parseActive(value);
  return { ...active, mandate_key_required: active.mandate_key_required ?? false };
}

export const meetingsResponse = response("meetings", { meetings: array(meeting), timezone });

export const preferencesResponse = response("meeting-preferences", {
  auto_meeting_title: boolean,
  confirm_before_agreeing: boolean,
  private_calendar: boolean,
  keep_across_weeks: boolean,
  default_duration_minutes: integer,
  minimum_duration_minutes: integer,
  confirmation_timeout_minutes: integer,
});
