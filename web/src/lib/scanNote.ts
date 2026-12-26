import { useTranslation } from "react-i18next";
import { useAuth } from "../app/auth";
import type { Scanned } from "../components/StockScanBox";
import { displayName } from "../features/products/types";

/** Names the scans that are not dealt with yet; empty if there are none. */
export function useScanNote(): (waiting: readonly Scanned[], open: number) => string {
  const { t } = useTranslation();
  const locale = useAuth().me!.store.default_locale;
  return (waiting, open) =>
    [
      ...(waiting.length > 0 ? [t("scanBox.unfinishedWaiting", { names: waiting.map((s) => displayName(s.name, locale)).join(", ") })] : []),
      ...(open > 0 ? [t("scanBox.unfinishedLooking", { count: open })] : []),
    ].join(" ");
}
