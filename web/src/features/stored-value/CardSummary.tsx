import { useTranslation } from "react-i18next";
import type { Card } from "./api";

/** What a looked-up card is: masked code, status and balance. Never the full code. */
export function CardSummary({ card, money, expiry }: { card: Card; money: (minor: number) => string; expiry?: string }) {
  const { t } = useTranslation();
  return (
    <dl className="card-summary">
      <dt>{t("storedValue.card")}</dt>
      <dd><bdi dir="ltr">{card.code_masked}</bdi></dd>
      <dt>{t("storedValue.kindLabel")}</dt>
      <dd>{t(`storedValue.kind.${card.kind}`)}</dd>
      <dt>{t("storedValue.statusLabel")}</dt>
      <dd>{t(`storedValue.status.${card.status}`)}</dd>
      <dt>{t("storedValue.balance")}</dt>
      <dd><bdi dir="ltr">{money(card.balance_minor)}</bdi></dd>
      {expiry && (
        <>
          <dt>{t("storedValue.expires")}</dt>
          <dd><bdi dir="ltr">{expiry}</bdi></dd>
        </>
      )}
    </dl>
  );
}
