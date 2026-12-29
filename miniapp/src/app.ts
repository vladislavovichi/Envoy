import { t } from "./locale";
import { ApiError, type ActiveStatus, type ApiClient } from "./api";
import { OwnerKey, type SigningChallenge } from "./crypto";
import { DraftStore } from "./draft";
import { buildMandate, describeChanges, type MeetingState } from "./mandate";

export type Mode = "sign" | "view";

export const SIGNING_UNAVAILABLE =
  t("signing.storage_required");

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
  enroll: t("common.owner_key"),
  set_recovery: t("common.recovery_code"),
  recover_owner: t("signing.revoke_key_title"),
  mandate: t("signing.publish_title"),
  mandate_policy: t("app.mandate_key_policy"),
  cancel_mandate: t("signing.cancel_title"),
  delegate: t("signing.delegate_title"),
  escalation: t("signing.confirm_title"),
  revoke_key: t("signing.revoke_agent_title"),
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
    return { challenge, title: TITLES.enroll, details: [t("signing.fingerprint", { fingerprint: publicKey.slice(0, 16) })] };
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
        t("signing.cancel_republish"),
        t("signing.cancel_existing"),
      ],
    };
  }

  async prepareMandatePolicy(required: boolean): Promise<PendingConfirmation> {
    this.requireSigning();
    const challenge = await this.api.challenge("mandate_policy", { required });
    return {
      challenge,
      title: TITLES.mandate_policy,
      details: [t(required ? "app.enable_mandate_key_hint" : "app.disable_mandate_key_hint")],
    };
  }

  async prepareCopy(): Promise<PendingConfirmation> {
    this.requireSigning();
    const current = this.status?.mandate;
    if (!current) throw new Error(t("signing.publish_required"));
    const challenge = await this.api.challenge("mandate", { copy_active: true, expected_mandate_id: current.id });
    return {
      challenge,
      title: TITLES.mandate,
      details: [t("signing.publish_copy", { version: current.version })],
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
