import { useTranslation } from "react-i18next";
import { useAuth } from "../../app/auth";
import { displayName } from "../products/types";
import type { CountStatus, CountSummary } from "./types";

/** Where a count stands, in words; the colour only repeats it. */
export function CountBadge({ status }: { status: CountStatus }) {
  const { t } = useTranslation();
  const colour = { open: "partly_received", review: "sent", posting: "sent", posted: "received", cancelled: "cancelled" }[status];
  return <span className={`badge badge--${colour}`}>{t(`counts.statuses.${status}`)}</span>;
}

/** What a count is of: "Whole shop", or the category's name. */
export function useScopeText(): (count: Pick<CountSummary, "scope" | "category_name">) => string {
  const { t } = useTranslation();
  const locale = useAuth().me!.store.default_locale;
  return ({ scope, category_name }) =>
    scope === "category" ? t("counts.ofCategory", { name: `\u2068${displayName(category_name ?? {}, locale)}\u2069` }) : t(`counts.scopes.${scope}`);
}
