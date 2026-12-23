import { createElement } from "react";
import i18next from "i18next";
import type { Store } from "../../app/auth";
import { isRtl } from "../../i18n";
import { formatMoney, formatQuantity } from "../../lib/format";
import { displayName } from "../products/types";
import { barcodeSvg, retailFormat } from "../till/barcode";
import { printElement } from "../till/printDoc";
import { usableLocale } from "../till/Receipt";
import type { Sticker } from "./api";
import "./labels.css";

type Props = { stickers: Sticker[]; size: string; store: Store };

/**
 * Reduced-price stickers, one per page of the label printer, in the store's language. The codes
 * live only in the print root, which is removed when printing ends.
 */
export function MarkdownStickers({ stickers, size, store }: Props) {
  const locale = usableLocale(store.default_locale);
  const t = i18next.getFixedT(locale);
  const money = (minor: number) => formatMoney(minor, store.currency_exponent, store.currency_code, locale);
  // use_by is a calendar date: format it in UTC so that no timezone moves it to another day.
  const day = (date: string) =>
    new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeZone: "UTC" }).format(new Date(`${date}T00:00:00Z`));
  return (
    <>
      {stickers.map((s) => (
        <div key={s.code} className={`sticker sticker--${size}`} dir={isRtl(locale) ? "rtl" : "ltr"} lang={locale}>
          <div className="sticker__title">{t("labels.print.reduced")}</div>
          <div className="sticker__name" dir="auto">{displayName(s.name as Record<string, string>, locale)}</div>
          {s.quantity_grams !== null && (
            <div className="sticker__small"><bdi>{formatQuantity(s.quantity_grams / 1000, "weight", locale)}</bdi></div>
          )}
          <div className="sticker__prices">
            <s><bdi>{money(s.original_minor)}</bdi></s>
            <strong className="sticker__new"><bdi>{money(s.price_minor)}</bdi></strong>
          </div>
          {s.use_by && <div className="sticker__small">{t("labels.print.useBy", { date: day(s.use_by) })}</div>}
          <div dangerouslySetInnerHTML={{
            __html: barcodeSvg(s.code, t("labels.barcode"), { format: retailFormat(s.code), className: "sticker__barcode", stretch: true }),
          }} />
          <div className="sticker__digits" dir="ltr">{s.code}</div>
        </div>
      ))}
    </>
  );
}

export function printStickers(props: Props): void {
  printElement(createElement(MarkdownStickers, props), "stickers-print-root", "printing-stickers");
}
