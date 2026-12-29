import { ApiError } from "./api";
import { SIGNING_UNAVAILABLE } from "./app";
import { t } from "./locale";
import { StorageUnavailable } from "./storage";

export function explain(error: unknown): string {
  if (error instanceof StorageUnavailable) {
    return error.area === "SecureStorage" && error.code === "UNSUPPORTED"
      ? SIGNING_UNAVAILABLE
      : t("app.storage_unavailable");
  }
  if (error instanceof ApiError) {
    if (error.reason === "subscription_required") {
      return t("app.edit_subscription");
    }
    if (error.status === 401 || error.status === 403) {
      return t("app.reopen");
    }
    if (error.status >= 500) {
      return t("app.unavailable");
    }
    const messages: Record<string, string> = {
      bad_recovery: t("app.recovery_invalid"),
      recovery_exists: t("app.recovery_exists"),
      stale_key: t("app.stale_key"),
      already_enrolled: t("app.already_enrolled"),
      invalid_mandate: t("app.invalid_terms"),
      challenge_expired: t("app.expired_signature"),
      stale_version: t("app.stale_terms"),
      signing_required: t("app.mandate_key_changed"),
    };
    return messages[error.reason] ?? t("app.action_error");
  }
  if (error instanceof TypeError) return t("app.network_error");
  return error instanceof Error ? error.message : t("app.retry_hint");
}

export function formatDate(value: string, formatter: Intl.DateTimeFormat): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : formatter.format(date);
}

export const isAccessLost = (error: unknown) => error instanceof ApiError && [401, 403].includes(error.status);
