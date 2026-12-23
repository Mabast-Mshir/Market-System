import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch } from "../../api/client";
import type { components } from "../../api/schema";
import { useAuth } from "../../app/auth";
import { apiErrorText } from "../../lib/errors";
import { formatMoney } from "../../lib/format";
import { useCheckoutSettings } from "../tills/api";
import { promotionName } from "../promotions/promotionText";
import { printWithBodyClass } from "../till/printDoc";
import { businessDayAt } from "./storeTime";
import "./zreport.css";

export type ZReport = components["schemas"]["ZReport"];
type Till = components["schemas"]["TillOut"];

const WHOLE_STORE = "";

export function ZReportPage() {
  const { t, i18n } = useTranslation();
  const { me, can } = useAuth();
  const store = me!.store;
  const [day, setDay] = useState(() =>
    businessDayAt(new Date(), store.timezone, store.business_day_cutoff ?? "04:00"),
  );
  const [till, setTill] = useState(WHOLE_STORE);
  const money = (minor: number) => formatMoney(minor, store.currency_exponent, store.currency_code, i18n.language);
  const num = (text: string) => <bdi dir="ltr">{text}</bdi>;
  const cell = (minor: number | null) => (minor === null ? "—" : num(money(minor)));

  // The tills list needs tills.manage; without it no request is made and only "Whole store" is offered.
  const canTills = can("tills.manage");
  const tills = useQuery({ queryKey: ["tills"], retry: false, enabled: canTills, queryFn: () => apiFetch<Till[]>("/api/tills") });
  const report = useQuery({
    queryKey: ["z-report", day, till],
    enabled: day !== "",
    queryFn: () =>
      apiFetch<ZReport>(`/api/reports/z?${new URLSearchParams({ business_day: day, ...(till ? { till_id: till } : {}) })}`),
  });
  const r = report.data;
  // Tender labels come from the checkout settings (tills.manage, till.sell or settings.manage); the code stands in.
  const settings = useCheckoutSettings();
  const tenderLabel = (code: string) => {
    const c = settings.data?.tenders.find((x) => x.code === code);
    return c ? c.label[i18n.language] ?? c.label.en ?? code : code;
  };

  const variance = (minor: number | null) => {
    if (minor === null) return "—";
    const kind = minor < 0 ? "short" : minor > 0 ? "over" : "ok";
    return (
      <span className={`zreport__variance--${kind}`} data-variance={kind}>
        {num(money(minor))} · {t(`zreport.variance.${kind}`)}
      </span>
    );
  };

  return (
    <div className="zreport">
      <div className="toolbar zreport__controls">
        <h1>{t("zreport.title")}</h1>
        <div className="field">
          <label htmlFor="z-day">{t("zreport.day")}</label>
          <input id="z-day" type="date" value={day} onChange={(e) => setDay(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="z-till">{t("zreport.till")}</label>
          <select id="z-till" value={till} onChange={(e) => setTill(e.target.value)}>
            <option value={WHOLE_STORE}>{t("zreport.wholeStore")}</option>
            {(tills.data ?? []).map((x) => (
              <option key={x.id} value={x.id}>{x.code}</option>
            ))}
          </select>
        </div>
        <button type="button" className="btn" disabled={!r} onClick={() => printWithBodyClass("printing-zreport-a4")}>
          {t("zreport.printA4")}
        </button>
        <button type="button" className="btn" disabled={!r} onClick={() => printWithBodyClass("printing-zreport-slip")}>
          {t("zreport.print80")}
        </button>
      </div>
      {report.isError && <p role="alert" className="form-error">{apiErrorText(report.error)}</p>}
      {report.isLoading && <p role="status">{t("app.loading")}</p>}
      {r && (
        <div data-testid="z-body">
          <div className="zreport__print-head">
            <strong>{store.name}</strong> · {t("zreport.title")} · {num(r.business_day)} ·{" "}
            {r.till ? num(r.till.code) : t("zreport.wholeStore")}
          </div>
          {(r.shifts_spanning_cutoff > 0 || r.open_shifts > 0) && (
            <div role="alert" className="zreport__warning">
              {r.shifts_spanning_cutoff > 0 && (
                <p>{t("zreport.spansCutoff", { count: r.shifts_spanning_cutoff })}</p>
              )}
              {r.open_shifts > 0 && <p>{t("zreport.openShifts", { count: r.open_shifts })}</p>}
            </div>
          )}

          <section className="zreport__section" aria-labelledby="z-sales">
            <h2 id="z-sales">{t("zreport.sales")}</h2>
            <table className="table"><tbody>
              <tr><th scope="row">{t("zreport.count")}</th><td className="num">{num(String(r.sales.count))}</td></tr>
              <tr><th scope="row">{t("zreport.amount")}</th><td className="num">{cell(r.sales.amount_minor)}</td></tr>
              <tr><th scope="row">{t("zreport.tax")}</th><td className="num">{cell(r.sales.tax_minor)}</td></tr>
              <tr><th scope="row">{t("zreport.discount")}</th><td className="num">{cell(r.sales.discount_minor)}</td></tr>
              <tr><th scope="row">{t("zreport.cashRounding")}</th><td className="num">{cell(r.sales.cash_rounding_minor)}</td></tr>
              <tr><th scope="row">{t("zreport.total")}</th><td className="num">{cell(r.sales.total_minor)}</td></tr>
              {/* The total takes in gift cards sold, which are money owed and not goods. */}
              <tr><th scope="row">{t("zreport.goodsSales")}</th><td className="num">{cell(r.sales.goods_total_minor)}</td></tr>
              <tr><th scope="row">{t("zreport.cardsSold")}</th><td className="num">{cell(r.sales.card_loads_minor)}</td></tr>
            </tbody></table>
          </section>

          <section className="zreport__section" aria-labelledby="z-bands">
            <h2 id="z-bands">{t("zreport.taxBands")}</h2>
            <table className="table">
              <thead><tr>
                <th>{t("zreport.rate")}</th><th className="num">{t("zreport.amount")}</th><th className="num">{t("zreport.tax")}</th>
              </tr></thead>
              <tbody>
                {r.tax_bands.map((b) => (
                  <tr key={b.rate_bp}>
                    <td>{num(`${b.rate_bp / 100}%`)}</td>
                    <td className="num">{cell(b.amount_minor)}</td>
                    <td className="num">{cell(b.tax_minor)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>

          <section className="zreport__section" aria-labelledby="z-tenders">
            <h2 id="z-tenders">{t("zreport.tenders")}</h2>
            <table className="table">
              <thead><tr>
                <th>{t("zreport.method")}</th><th className="num">{t("zreport.salesIn")}</th>
                <th className="num">{t("zreport.refundsOut")}</th><th className="num">{t("zreport.net")}</th>
              </tr></thead>
              <tbody>
                {r.tenders.map((x) => (
                  <tr key={x.method}>
                    <td dir="auto">{tenderLabel(x.method)}</td>
                    <td className="num">{cell(x.sales_minor)}</td>
                    <td className="num">{cell(x.refunds_minor)}</td>
                    <td className="num">{cell(x.net_minor)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="form-note">{t("zreport.identity")}</p>
          </section>

          <section className="zreport__section" aria-labelledby="z-promotions">
            <h2 id="z-promotions">{t("zreport.promotions")}</h2>
            <table className="table">
              <thead><tr>
                <th>{t("zreport.promotion")}</th><th className="num">{t("zreport.sales")}</th><th className="num">{t("zreport.discount")}</th>
              </tr></thead>
              <tbody>
                {r.promotions.map((p) => (
                  <tr key={p.promotion_id}>
                    <td dir="auto">{promotionName(p.name, i18n.language, store.default_locale)}</td>
                    <td className="num">{num(String(p.count_sales))}</td>
                    <td className="num">{cell(p.discount_minor)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>

          <section className="zreport__section" aria-labelledby="z-refunds">
            <h2 id="z-refunds">{t("zreport.refunds")}</h2>
            <table className="table"><tbody>
              <tr><th scope="row">{t("zreport.count")}</th><td className="num">{num(String(r.refunds.count))}</td></tr>
              <tr><th scope="row">{t("zreport.withReceipt")}</th><td className="num">{cell(r.refunds.with_receipt_minor)}</td></tr>
              <tr><th scope="row">{t("zreport.withoutReceipt")}</th><td className="num">{cell(r.refunds.without_receipt_minor)}</td></tr>
              <tr><th scope="row">{t("zreport.cashRounding")}</th><td className="num">{cell(r.refunds.cash_rounding_minor)}</td></tr>
              <tr><th scope="row">{t("zreport.total")}</th><td className="num">{cell(r.refunds.total_minor)}</td></tr>
            </tbody></table>
          </section>

          <section className="zreport__section" aria-labelledby="z-loyalty">
            <h2 id="z-loyalty">{t("zreport.loyalty.title")}</h2>
            <table className="table"><tbody>
              <tr><th scope="row">{t("zreport.loyalty.earned")}</th><td className="num">{num(String(r.loyalty.points_earned))}</td></tr>
              <tr><th scope="row">{t("zreport.loyalty.redeemed")}</th><td className="num">{num(String(r.loyalty.points_redeemed))}</td></tr>
              <tr><th scope="row">{t("zreport.loyalty.reversed")}</th><td className="num">{num(String(r.loyalty.points_reversed))}</td></tr>
            </tbody></table>
          </section>

          <section className="zreport__section" aria-labelledby="z-stored">
            <h2 id="z-stored">{t("zreport.storedValue.title")}</h2>
            <table className="table"><tbody>
              <tr><th scope="row">{t("zreport.storedValue.activated")}</th><td className="num">{num(String(r.stored_value.gift_cards_activated))}</td></tr>
              <tr><th scope="row">{t("zreport.storedValue.loads")}</th><td className="num">{cell(r.stored_value.loads_minor)}</td></tr>
              <tr><th scope="row">{t("zreport.storedValue.redeemedGiftCard")}</th><td className="num">{cell(r.stored_value.redeemed_by_kind.gift_card)}</td></tr>
              <tr><th scope="row">{t("zreport.storedValue.redeemedStoreCredit")}</th><td className="num">{cell(r.stored_value.redeemed_by_kind.store_credit)}</td></tr>
              <tr><th scope="row">{t("zreport.storedValue.refundedToCards")}</th><td className="num">{cell(r.stored_value.refunded_to_cards_minor)}</td></tr>
              <tr><th scope="row">{t("zreport.storedValue.creditIssued")}</th><td className="num">{cell(r.stored_value.store_credit_issued_minor)}</td></tr>
            </tbody></table>
          </section>

          <section className="zreport__section" aria-labelledby="z-voids">
            <h2 id="z-voids">{t("zreport.voids")}</h2>
            <table className="table"><tbody>
              <tr><th scope="row">{t("zreport.voidLines")}</th>
                <td className="num">{num(String(r.voids.lines_count))} · {cell(r.voids.lines_minor)}</td></tr>
              <tr><th scope="row">{t("zreport.voidBaskets")}</th>
                <td className="num">{num(String(r.voids.baskets_count))} · {cell(r.voids.baskets_minor)}</td></tr>
            </tbody></table>
          </section>

          <section className="zreport__section" aria-labelledby="z-drawer">
            <h2 id="z-drawer">{t("zreport.drawer")}</h2>
            <table className="table"><tbody>
              <tr><th scope="row">{t("zreport.noSales")}</th>
                <td className="num">{num(String(r.drawer.no_sales))}</td></tr>
              <tr><th scope="row">{t("zreport.reprints")}</th>
                <td className="num">{num(String(r.drawer.reprints))}</td></tr>
            </tbody></table>
          </section>

          <section className="zreport__section" aria-labelledby="z-cash">
            <h2 id="z-cash">{t("zreport.cash")}</h2>
            <table className="table"><tbody>
              <tr><th scope="row">{t("zreport.floats")}</th><td className="num">{cell(r.cash.floats_minor)}</td></tr>
              <tr><th scope="row">{t("zreport.cashSales")}</th><td className="num">{cell(r.cash.sales_minor)}</td></tr>
              <tr><th scope="row">{t("zreport.cashRefunds")}</th><td className="num">{cell(r.cash.refunds_minor)}</td></tr>
              <tr><th scope="row">{t("zreport.paidIn")}</th><td className="num">{cell(r.cash.paid_in_minor)}</td></tr>
              <tr><th scope="row">{t("zreport.paidOut")}</th><td className="num">{cell(r.cash.paid_out_minor)}</td></tr>
              <tr><th scope="row">{t("zreport.pickups")}</th><td className="num">{cell(r.cash.pickups_minor)}</td></tr>
              <tr><th scope="row">{t("zreport.expected")}</th><td className="num">{cell(r.cash.expected_minor)}</td></tr>
              <tr><th scope="row">{t("zreport.variance.label")}</th><td className="num">{variance(r.variance_minor)}</td></tr>
            </tbody></table>
          </section>

          <section className="zreport__section" aria-labelledby="z-shifts">
            <h2 id="z-shifts">{t("zreport.shifts")}</h2>
            <div className="table-scroll">
              <table className="table">
                <thead><tr>
                  <th>{t("zreport.till")}</th><th>{t("zreport.cashier")}</th><th>{t("zreport.opened")}</th>
                  <th>{t("zreport.closed")}</th><th className="num">{t("zreport.expected")}</th>
                  <th className="num">{t("zreport.counted")}</th><th className="num">{t("zreport.variance.label")}</th>
                </tr></thead>
                <tbody>
                  {r.shifts.map((s) => (
                    <tr key={s.id}>
                      <td>{num(s.till_code)}</td>
                      <td dir="auto">{s.cashier}</td>
                      <td>{num(new Date(s.opened_at).toLocaleString(i18n.language, { timeZone: store.timezone }))}</td>
                      <td>
                        {s.closed_at
                          ? num(new Date(s.closed_at).toLocaleString(i18n.language, { timeZone: store.timezone }))
                          : t("zreport.stillOpen")}
                        {s.spans_cutoff && <> · <strong>{t("zreport.spans")}</strong></>}
                      </td>
                      <td className="num">{cell(s.expected_minor)}</td>
                      <td className="num">{cell(s.counted_minor)}</td>
                      <td className="num">{variance(s.variance_minor)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <section className="zreport__section" aria-labelledby="z-manual">
            <h2 id="z-manual">{t("zreport.manual")}</h2>
            <table className="table"><tbody>
              <tr><th scope="row">{t("zreport.count")}</th><td className="num">{num(String(r.manual.count))}</td></tr>
              <tr><th scope="row">{t("zreport.total")}</th><td className="num">{cell(r.manual.total_minor)}</td></tr>
            </tbody></table>
          </section>
        </div>
      )}
    </div>
  );
}
