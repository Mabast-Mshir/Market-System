import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch } from "../../api/client";
import type { components } from "../../api/schema";
import { useAuth } from "../../app/auth";
import { apiErrorText } from "../../lib/errors";
import { formatMoney } from "../../lib/format";
import { businessDayAt } from "../reports/storeTime";

type Report = components["schemas"]["LiabilityReport"];

const MOVEMENTS = [
  ["issued", "issued_minor"], ["loaded", "loaded_minor"], ["redeemed", "redeemed_minor"],
  ["refunded", "refunded_minor"], ["expired", "expired_minor"], ["adjusted", "adjusted_minor"],
] as const;

/** Money owed to customers: gift cards, store credit and points. A debt, never sales. */
export function StoredValueReportPage() {
  const { t, i18n } = useTranslation();
  const store = useAuth().me!.store;
  const today = () => businessDayAt(new Date(), store.timezone, store.business_day_cutoff ?? "04:00");
  const [from, setFrom] = useState(today);
  const [to, setTo] = useState(today);
  const report = useQuery({
    queryKey: ["stored-value-report", from, to],
    enabled: from !== "" && to !== "",
    queryFn: () => apiFetch<Report>(`/api/reports/stored-value?${new URLSearchParams({ from, to })}`),
  });
  const r = report.data;
  const money = (minor: number) => (
    <bdi dir="ltr">{formatMoney(minor, store.currency_exponent, store.currency_code, i18n.language)}</bdi>
  );
  const line = (label: string, value: React.ReactNode) => (
    <tr><th scope="row">{label}</th><td className="num">{value}</td></tr>
  );

  return (
    <section aria-labelledby="owed-title">
      <h1 id="owed-title">{t("storedValue.report.title")}</h1>
      <div className="toolbar">
        <div className="field">
          <label htmlFor="owed-from">{t("storedValue.report.from")}</label>
          <input id="owed-from" type="date" value={from} onChange={(e) => setFrom(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="owed-to">{t("storedValue.report.to")}</label>
          <input id="owed-to" type="date" value={to} onChange={(e) => setTo(e.target.value)} />
        </div>
      </div>
      {report.isError && <p role="alert" className="form-error">{apiErrorText(report.error)}</p>}
      {report.isLoading && <p role="status">{t("app.loading")}</p>}
      {r && (
        <>
          <h2 id="owed-now">{t("storedValue.report.outstanding")}</h2>
          <table className="table" aria-labelledby="owed-now"><tbody>
            {line(t("storedValue.report.giftCards"), money(r.outstanding.gift_card_minor))}
            {line(t("storedValue.report.storeCredit"), money(r.outstanding.store_credit_minor))}
            {line(t("storedValue.report.total"), money(r.outstanding.gift_card_minor + r.outstanding.store_credit_minor))}
            {line(t("storedValue.report.accounts"), <bdi dir="ltr">{r.outstanding.accounts}</bdi>)}
          </tbody></table>

          <h2 id="owed-period">{t("storedValue.report.period")}</h2>
          <table className="table" aria-labelledby="owed-period">
            <thead>
              <tr>
                <th />
                <th className="num">{t("storedValue.report.giftCards")}</th>
                <th className="num">{t("storedValue.report.storeCredit")}</th>
              </tr>
            </thead>
            <tbody>
              {MOVEMENTS.map(([name, key]) => (
                <tr key={name}>
                  <th scope="row">{t(`storedValue.report.movement.${name}`)}</th>
                  <td className="num">{money(r.period.gift_card[key])}</td>
                  <td className="num">{money(r.period.store_credit[key])}</td>
                </tr>
              ))}
            </tbody>
          </table>

          <h2 id="owed-points">{t("storedValue.report.points")}</h2>
          <table className="table" aria-labelledby="owed-points"><tbody>
            {line(t("storedValue.report.pointsCount"), <bdi dir="ltr">{r.points.outstanding_points}</bdi>)}
            {line(t("storedValue.report.pointsValue"), money(r.points.outstanding_value_minor))}
          </tbody></table>
        </>
      )}
    </section>
  );
}
