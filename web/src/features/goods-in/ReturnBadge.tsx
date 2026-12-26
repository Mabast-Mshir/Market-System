import { useTranslation } from "react-i18next";

/** Whether a return to a supplier stands, in words. */
export function ReturnBadge({ status }: { status: "posted" | "voided" }) {
  const { t } = useTranslation();
  return <span className={`badge badge--${status === "posted" ? "received" : "cancelled"}`}>{t(`supplierReturns.statuses.${status}`)}</span>;
}
