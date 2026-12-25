import { useTranslation } from "react-i18next";
import type { LineState } from "../../lib/pendingLines";
import type { ReceiptStatus } from "./types";

/** Where a delivery stands, in words; the colour only repeats it. */
export function ReceiptBadge({ status }: { status: ReceiptStatus }) {
  const { t } = useTranslation();
  const colour = { draft: "partly_received", posted: "received", cancelled: "cancelled" }[status];
  return <span className={`badge badge--${colour}`}>{t(`goodsIn.statuses.${status}`)}</span>;
}

const SIGNS = { saving: "…", saved: "✓", unsaved: "!", attention: "⚠" } as const;

/** Whether a line is safe, in words and with a sign. */
export function LineStateBadge({ state }: { state: LineState | "saved" }) {
  const { t } = useTranslation();
  return (
    <span className={`line-state line-state--${state}`}>
      <span className="line-state__sign" aria-hidden="true">{SIGNS[state]}</span>
      {t(`pending.${state}`)}
    </span>
  );
}
