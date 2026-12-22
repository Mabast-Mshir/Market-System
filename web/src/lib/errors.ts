import i18next from "i18next";
import { ApiError } from "../api/client";
import { errorMessage } from "../i18n";

/**
 * Text for any error thrown by an API call: `errors.<code>`, else the server's message.
 * A 422 whose code has no translation shows the generic validation message instead, because
 * the server's text for those is a developer-facing English sentence.
 */
export function apiErrorText(e: unknown): string {
  if (!(e instanceof ApiError)) return i18next.t("errors.internal_error");
  if (e.status === 422 && !i18next.exists(`errors.${e.code}`)) return i18next.t("errors.validation_failed");
  return errorMessage(e);
}
