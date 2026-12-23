import { createElement } from "react";
import i18next from "i18next";
import type { Store } from "../../app/auth";
import { isRtl } from "../../i18n";
import { formatMoney } from "../../lib/format";
import { promotionText } from "../promotions/promotionText";
import { barcodeSvg, retailFormat } from "../till/barcode";
import { printElement } from "../till/printDoc";
import { usableLocale } from "../till/Receipt";
import type { LabelContent } from "./api";
import { paginate, sheetOf } from "./sheets";
import "./labels.css";

type Props = { labels: LabelContent[]; sheet: string; start: number; store: Store };

/**
 * One shelf label, in the store's language. Rendered to static markup for printing, so it holds
 * no state and uses no context.
 */
function Label({ label, store }: { label: LabelContent & { price_minor: number }; store: Store }) {
  const locale = usableLocale(store.default_locale);
  const t = i18next.getFixedT(locale);
  const money = (minor: number) => formatMoney(minor, store.currency_exponent, store.currency_code, locale);
  // ends_at is the first moment the promotion no longer applies: show the last day it does.
  const lastDay = (iso: string) =>
    new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeZone: store.timezone }).format(new Date(Date.parse(iso) - 1));
  const svg = label.barcode
    ? barcodeSvg(label.barcode, t("labels.barcode"), { format: retailFormat(label.barcode), className: "label__barcode", stretch: true })
    : "";
  return (
    <div className="label" dir={isRtl(locale) ? "rtl" : "ltr"} lang={locale}>
      <div className="label__name" dir="auto">{label.name}</div>
      <div className="label__price"><bdi>{money(label.price_minor)}</bdi></div>
      <div className="label__unit">
        {t(label.unit_price_text_kind === "per_kg" ? "labels.print.perKg" : "labels.print.each", { price: money(label.price_minor) })}
      </div>
      {label.promotion && (
        <div className="label__promo">
          {promotionText(label.promotion.summary, t, money)} · {t("labels.print.until", { date: lastDay(label.promotion.ends_at) })}
        </div>
      )}
      {label.member_price_minor !== null && (
        <div className="label__member">{t("labels.print.member", { price: money(label.member_price_minor) })}</div>
      )}
      {label.barcode && (
        <div className="label__code">
          <span dangerouslySetInnerHTML={{ __html: svg }} />
          <span className="label__digits" dir="ltr">{label.barcode}</span>
        </div>
      )}
    </div>
  );
}

/** Whether a label can be printed: a product with no price at that moment has none. */
export const priced = (label: LabelContent): label is LabelContent & { price_minor: number } => label.price_minor !== null;

/**
 * A4 sheets of shelf labels. The sheet is always left-to-right: its margins and positions are
 * those of the physical paper, whatever language the labels are in.
 */
export function ShelfLabelSheet({ labels, sheet, start, store }: Props) {
  const preset = sheetOf(sheet);
  const { columns, width, height, marginTop, marginLeft, columnGap } = preset;
  return (
    <>
      {paginate(labels.filter(priced), preset, start).map((cells, page) => (
        <div
          key={page}
          dir="ltr"
          className={`label-sheet label-sheet--${sheet}`}
          style={{
            gridTemplateColumns: `repeat(${columns}, ${width}mm)`,
            gridAutoRows: `${height}mm`,
            columnGap: `${columnGap}mm`,
            paddingBlockStart: `${marginTop}mm`,
            paddingInlineStart: `${marginLeft}mm`,
          }}
        >
          {cells.map((cell, i) => (
            <div key={i} className="label-cell">
              {cell && <Label label={cell} store={store} />}
            </div>
          ))}
        </div>
      ))}
    </>
  );
}

export function printShelfLabels(props: Props): void {
  printElement(createElement(ShelfLabelSheet, props), "labels-print-root", "printing-labels");
}
