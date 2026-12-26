import i18next from "i18next";
import { formatDateTime } from "./format";

/**
 * What to say when the server answered a repeated request: never that something was recorded now.
 * The key is settled by then, so a different entry that looks the same can be entered again.
 */
export function alreadyRecorded(at: string, timezone: string): string {
  return i18next.t("alreadyRecorded", { time: formatDateTime(at, i18next.language, timezone) });
}
