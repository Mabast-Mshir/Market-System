import { useTranslation } from "react-i18next";
import type { OrderStatus } from "./types";

/** Where an order stands, in words; the colour only repeats it. */
export function StatusBadge({ status, closedShort }: { status: OrderStatus; closedShort: boolean }) {
  const { t } = useTranslation();
  return <span className={`badge badge--${status}`}>{t(closedShort ? "orders.statuses.closed_short" : `orders.statuses.${status}`)}</span>;
}
