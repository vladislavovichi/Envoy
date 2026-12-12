import { ApiError, type ActiveStatus, type ApiClient } from "./api";
import { OwnerKey, type SigningChallenge } from "./crypto";
import { DraftStore } from "./draft";
import { buildMandate, describeChanges, type MeetingState } from "./mandate";

export type Mode = "sign" | "view";

export const SIGNING_UNAVAILABLE =
  "Для подписи откройте Mini App в актуальной версии Telegram на устройстве с поддержкой защищённого хранилища.";

export interface PendingConfirmation {
  challenge: SigningChallenge;
  title: string;
  details: string[];
}

export interface ConfirmationOutcome {
  status: "confirmed" | "unknown";
  result?: Record<string, unknown>;
  active: ActiveStatus | null;
}

const TITLES: Record<SigningChallenge["purpose"], string> = {
  enroll: "Ключ владельца",
  set_recovery: "Резервный код",
  recover_owner: "Отзыв ключа владельца",
  mandate: "Публикация условий",
  cancel_mandate: "Отменить условия?",
  delegate: "Доступ агента",
  escalation: "Подтверждение сделки",
  revoke_key: "Отозвать ключ агента",
};

export class MiniApp {
  mode: Mode = "view";
  status: ActiveStatus | null = null;

  constructor(
    private readonly api: ApiClient,
    private readonly key: OwnerKey,
    private readonly drafts: DraftStore,
    private readonly retries: number = 3,
  ) {}

  async init(): Promise<ActiveStatus> {
    this.status = await this.api.active();
    this.mode = await this.key.checkSupport() ? "sign" : "view";
    if (this.mode === "sign" && this.status.owner_key) await this.key.select(this.status.owner_key);
    return this.status;
  }

  async saveDraft(state: MeetingState): Promise<void> {
    await this.drafts.save(state);
  }

  loadDraft(defaults: MeetingState): Promise<MeetingState> {
    return this.drafts.load(defaults);
  }

  private requireSigning(): void {
    if (this.mode !== "sign") {
      throw new Error(SIGNING_UNAVAILABLE);
    }
  }

  async prepareEnroll(): Promise<PendingConfirmation> {
    this.requireSigning();
    const publicKey = await this.key.create();
    const challenge = await this.api.challenge("enroll", { public_key: publicKey });
    return { challenge, title: TITLES.enroll, details: [`Отпечаток ключа — ${publicKey.slice(0, 16)}…`] };
  }

  async preparePublish(
    state: MeetingState,
    current = this.status?.mandate ?? null,
    defaultTimezone = state.timezone,
  ): Promise<PendingConfirmation> {
    this.requireSigning();
    const body = buildMandate(state, current?.body, defaultTimezone);
    const challenge = await this.api.challenge("mandate", { body, expected_mandate_id: current?.id ?? null });
    return {
      challenge,
      title: TITLES.mandate,
      details: describeChanges(current?.body ?? null, body),
    };
  }

  async prepareCancel(displayed: NonNullable<ActiveStatus["mandate"]>): Promise<PendingConfirmation> {
    this.requireSigning();
    const challenge = await this.api.challenge("cancel_mandate", { expected_mandate_id: displayed.id });
    return {
      challenge,
      title: TITLES.cancel_mandate,
      details: [
        "Чтобы начать новые переговоры, нужно будет снова опубликовать условия.",
        "Текущие переговоры и назначенные встречи сохранятся.",
      ],
    };
  }

  async prepareCopy(): Promise<PendingConfirmation> {
    this.requireSigning();
    const current = this.status?.mandate;
    if (!current) throw new Error("Сначала опубликуйте условия встречи.");
    const challenge = await this.api.challenge("mandate", { copy_active: true, expected_mandate_id: current.id });
    return {
      challenge,
      title: TITLES.mandate,
      details: [`Вы подпишете условия версии ${current.version}. Они будут опубликованы как новая версия.`],
    };
  }

  async prepare(
    purpose: "delegate" | "escalation" | "revoke_key",
    params: Record<string, unknown> = {},
  ): Promise<PendingConfirmation> {
    this.requireSigning();
    const request = purpose === "delegate"
      ? { ...params, expected_mandate_id: this.status?.mandate?.id ?? null }
      : params;
    const challenge = await this.api.challenge(purpose, request);
    return { challenge, title: TITLES[purpose], details: Object.entries(params).map(([k, v]) => `${k}: ${String(v)}`) };
  }

  async approve(pending: PendingConfirmation): Promise<ConfirmationOutcome> {
    this.requireSigning();
    const signature = await this.key.signChallenge(pending.challenge);
    for (let attempt = 0; attempt < this.retries; attempt += 1) {
      try {
        const result = await this.api.confirm(pending.challenge.id, signature);
        this.status = await this.refresh();
        return { status: "confirmed", result, active: this.status };
      } catch (error) {
        if (error instanceof ApiError && error.status < 500) throw error;
      }
    }
    this.status = await this.refresh();
    return { status: "unknown", active: this.status };
  }

  private async refresh(): Promise<ActiveStatus | null> {
    try {
      return await this.api.active();
    } catch {
      return null;
    }
  }
}
