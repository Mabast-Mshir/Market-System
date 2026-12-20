import i18next from "i18next";
import { ApiError } from "../api/client";
import { errorMessage } from "../i18n";

/** Text for any error thrown by an API call: `errors.<code>`, else the server's message. */
export function apiErrorText(e: unknown): string {
  return e instanceof ApiError ? errorMessage(e) : i18next.t("errors.internal_error");
}
