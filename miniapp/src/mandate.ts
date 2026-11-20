import schema from "./generated/mandate.schema.json";

export interface MeetingState {
  slots: string[];
  timezone: string;
  places: string[];
  excluded: string[];
  time_weight: number;
  reservation: number;
  max_rounds: number;
  confirm_before_agreeing: boolean;
  private_calendar?: boolean;
  keep_across_weeks?: boolean;
  deposit_stars?: number;
}

export const DEPOSIT_PROVIDER = "stars";
export const DEPOSIT_WARNING =
  "Залог удерживает платформа Envoy, не Telegram. При срыве второй стороной вы получите подарок; " +
  "это не возврат суммы залога, а если подходящего подарка нет, компенсации не будет.";

export const SENSITIVE_FIELDS = ["time_weight", "reservation"] as const;

type JsonSchema = {
  properties?: Record<string, JsonSchema>;
  required?: string[];
  $defs?: Record<string, JsonSchema>;
  minimum?: number;
  maximum?: number;
  exclusiveMinimum?: number;
  $ref?: string;
  allOf?: JsonSchema[];
};

const root = schema as JsonSchema;

function definition(name: string): JsonSchema {
  const found = root.$defs?.[name];
  if (found === undefined) throw new Error(`Схема сервера не содержит ${name}`);
  return found;
}

export interface Bounds {
  min: number;
  max: number;
}

export function formBounds(): { reservation: Bounds; maxRounds: Bounds; deposit: Bounds } {
  const reservation = definition("Reservation").properties?.minimum_utility ?? {};
  const rounds = definition("Limits").properties?.max_rounds ?? {};
  const amount = definition("DepositPolicy").properties?.amount ?? {};
  return {
    deposit: { min: 0, max: amount.maximum ?? 10000 },
    reservation: { min: reservation.minimum ?? 0, max: reservation.maximum ?? 1 },
    maxRounds: {
      min: rounds.exclusiveMinimum !== undefined ? rounds.exclusiveMinimum + 1 : rounds.minimum ?? 1,
      max: 50,
    },
  };
}

export function requiredFields(): string[] {
  return [...(root.required ?? [])];
}

function zoneFormatter(timezone: string): Intl.DateTimeFormat {
  try {
    return new Intl.DateTimeFormat("en-US", {
      timeZone: timezone,
      hourCycle: "h23",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  } catch {
    throw new Error("Укажите часовой пояс, например Europe/Moscow.");
  }
}

function offsetMinutes(instant: number, formatter: Intl.DateTimeFormat): number {
  const parts = formatter.formatToParts(new Date(instant));
  const value = (type: string): string => parts.find((part) => part.type === type)?.value ?? "";
  const wall = Date.parse(
    `${value("year").padStart(4, "0")}-${value("month")}-${value("day")}T${value("hour")}:${value("minute")}:${value("second")}Z`,
  );
  return Math.round((wall - instant) / 60000);
}

export function zonedIso(local: string, timezone: string): string {
  return formatSlot(local, zoneFormatter(timezone));
}

function formatSlot(local: string, formatter: Intl.DateTimeFormat): string {
  const wall = Date.parse(`${local}Z`);
  if (!Number.isFinite(wall) || new Date(wall).toISOString().slice(0, 16) !== local) {
    throw new Error(`Проверьте дату и время: ${local}.`);
  }
  let offset = offsetMinutes(wall, formatter);
  offset = offsetMinutes(wall - offset * 60000, formatter);
  if (offsetMinutes(wall - offset * 60000, formatter) !== offset) {
    throw new Error(`Время ${local.replace("T", " ")} не существует в этом часовом поясе. Выберите другое время.`);
  }
  const sign = offset >= 0 ? "+" : "-";
  const absolute = Math.abs(offset);
  const hh = String(Math.floor(absolute / 60)).padStart(2, "0");
  const mm = String(absolute % 60).padStart(2, "0");
  return `${local}:00${sign}${hh}:${mm}`;
}

function rankValue(rank: number, size: number): number {
  return size === 1 ? 1 : 1 - rank / (size - 1);
}

function points(entries: Array<[number, number]>): Array<[number, number]> {
  const sorted = [...entries].sort((left, right) => left[0] - right[0]);
  if (sorted.length === 1) sorted.push([sorted[0]![0] + 1, sorted[0]![1]]);
  return sorted;
}

export function validate(state: MeetingState): string[] {
  const errors: string[] = [];
  const bounds = formBounds();
  if (state.slots.length === 0) errors.push("Добавьте хотя бы один вариант времени.");
  if (new Set(state.slots.map(slot => slot.split("/")[0])).size !== state.slots.length) errors.push("Удалите повторяющиеся варианты времени.");
  if (state.places.length === 0) errors.push("Добавьте хотя бы одно место.");
  if (new Set(state.places).size !== state.places.length) errors.push("Удалите повторяющиеся места.");
  if (!Number.isInteger(state.time_weight) || state.time_weight < 0 || state.time_weight > 100) {
    errors.push("Укажите приоритет времени целым числом от 0 до 100.");
  }
  if (!Number.isFinite(state.reservation) || state.reservation < bounds.reservation.min || state.reservation > bounds.reservation.max) {
    errors.push("Укажите минимальную оценку предложения от 0 до 1.");
  }
  if (!Number.isInteger(state.max_rounds) || state.max_rounds < bounds.maxRounds.min || state.max_rounds > bounds.maxRounds.max) {
    errors.push("Укажите лимит раундов в доступном диапазоне.");
  }
  const deposit = state.deposit_stars ?? 0;
  if (!Number.isInteger(deposit) || deposit < bounds.deposit.min || deposit > bounds.deposit.max) {
    errors.push(`Укажите залог целым числом от 0 до ${bounds.deposit.max} Stars.`);
  }
  return errors;
}

export function buildMandate(state: MeetingState): Record<string, unknown> {
  const errors = validate(state);
  if (errors.length > 0) throw new Error(errors.join("\n"));
  const formatter = zoneFormatter(state.timezone);
  const intervals = state.slots.map((slot) => {
    const [local = "", finish] = slot.split("/");
    const start = formatSlot(local, formatter);
    const end = finish === undefined ? null : formatSlot(finish.includes("T") ? finish : `${local.slice(0, 10)}T${finish}`, formatter);
    if (end && Date.parse(end) <= Date.parse(start)) throw new Error("Время окончания должно быть позже начала.");
    return { start, end };
  });
  const chronological = [...intervals].sort((left, right) => Date.parse(left.start) - Date.parse(right.start));
  const timeWeight = state.time_weight / 100;
  const mandate: Record<string, unknown> = {
    template: "meeting",
    meeting_timezone: state.timezone,
    issues: [
      {
        id: "time", kind: "datetime", choices: chronological.map(slot => slot.start),
        ...(chronological.some(slot => slot.end) ? { ends: chronological.map(slot => slot.end) } : {}),
      },
      { id: "place", kind: "place", choices: [...state.places] },
    ],
    utility: {
      weights: { time: timeWeight, place: Math.round((1 - timeWeight) * 1e9) / 1e9 },
      value_functions: {
        time: {
          points: points(
            intervals.map(({ start }, rank) => [Date.parse(start) / 1000, rankValue(rank, intervals.length)]),
          ),
        },
        place: {
          points: points(state.places.map((_, rank) => [rank, rankValue(rank, state.places.length)])),
        },
      },
    },
    hard_constraints:
      state.excluded.length === 0
        ? []
        : [{ kind: "cmp", issue: "place", op: "not_in", value: [...state.excluded] }],
    reservation: { minimum_utility: state.reservation },
    strategy: { kind: "time_dependent", params: { beta: 0.5 } },
    limits: { max_rounds: state.max_rounds },
    escalation: { always: state.confirm_before_agreeing ? ["accept_deal"] : [] },
  };
  const deposit = state.deposit_stars ?? 0;
  if (deposit > 0) {
    mandate.limits = { max_rounds: state.max_rounds, max_deposit: deposit };
    mandate.deposit = { required: "always", amount: deposit, provider: DEPOSIT_PROVIDER };
  }
  if (state.private_calendar) mandate.privacy = { psi_slots: true };
  if (state.keep_across_weeks) mandate.keep_across_weeks = true;
  return mandate;
}

export function describeChanges(
  before: Record<string, unknown> | null,
  after: Record<string, unknown>,
): string[] {
  if (before === null) return ["Будут опубликованы новые условия встречи."];
  const labels: Record<string, string> = {
    template: "тип встречи",
    meeting_timezone: "часовой пояс",
    keep_across_weeks: "срок действия",
    issues: "время и место",
    utility: "приоритеты",
    hard_constraints: "исключённые места",
    reservation: "минимальная оценка предложения",
    strategy: "стратегия переговоров",
    limits: "лимиты",
    escalation: "подтверждение встречи",
    deposit: "залог",
    privacy: "доступ к расписанию",
  };
  const changed = [...new Set([...Object.keys(before), ...Object.keys(after)])]
    .filter((key) => JSON.stringify(before[key]) !== JSON.stringify(after[key]))
    .map((key) => labels[key] ?? "дополнительные настройки");
  return changed.length ? [`Изменения — ${[...new Set(changed)].join(", ")}.`] : [];
}
