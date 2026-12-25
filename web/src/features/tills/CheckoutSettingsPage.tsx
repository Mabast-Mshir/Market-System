import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { ApiError } from "../../api/client";
import { useAuth } from "../../app/auth";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { amountExample, formatMajor, formatMoney, parseMoney } from "../../lib/format";
import {
  saveCheckoutSettings, settingsKey, useCheckoutSettings,
  type CheckoutSettings, type CheckoutSettingsPatch, type Tender,
} from "./api";
import { parseLayouts, readScaleBarcode } from "./scale";
import { SHEETS } from "../labels/sheets";

const HEADER_KEYS = ["legal_name", "address", "tax_id", "phone", "footer"] as const;

type LayoutRow = { pattern: string; value_kind: string; value_scale: string; sample: string };

const WHOLE = /^[0-9]+$/;
/** The loyalty number fields, in screen order, and whether each is an amount of money. */
const LOYALTY_FIELDS = [
  ["earn_points", false], ["earn_per_minor", true], ["redeem_points", false],
  ["redeem_value_minor", true], ["min_redeem_points", false], ["points_expiry_months", false],
] as const;
type LoyaltyKey = (typeof LOYALTY_FIELDS)[number][0];
/** The gift card and store credit number fields, and whether each is an amount of money. */
const CARD_FIELDS = [["gift_card_min_load_minor", true], ["gift_card_max_balance_minor", true], ["gift_card_expiry_months", false]] as const;
const CREDIT_REFUNDS = ["off", "no_receipt", "always"] as const;
/** Tender kinds the server knows by one fixed code, with no reference. */
const FIXED_KINDS = ["points", "gift_card", "store_credit"];
type CardKey = (typeof CARD_FIELDS)[number][0] | "store_credit_expiry_months";
/** The stock number fields, in days, with the server's limits. */
const STOCK_FIELDS = [["expiry_alert_days", 0, 60], ["reorder_sales_days", 7, 90], ["reorder_cover_days", 1, 60]] as const;
type StockKey = (typeof STOCK_FIELDS)[number][0];
const STICKER_SIZES = ["58x40", "50x30", "40x30"] as const;

/** JSON with sorted keys, so two equal values compare equal whatever their key order. */
function canonical(v: unknown): string {
  return JSON.stringify(v, (_k, x) =>
    x && typeof x === "object" && !Array.isArray(x)
      ? Object.fromEntries(Object.entries(x).sort(([a], [b]) => (a < b ? -1 : 1)))
      : x,
  );
}

function Preview({ index, row, exponent, currency, locale }: {
  index: number; row: LayoutRow; exponent: number; currency: string; locale: string;
}) {
  const { t } = useTranslation();
  if (row.sample.trim() === "") return null;
  let body;
  try {
    const [layout] = parseLayouts([{ pattern: row.pattern, value_kind: row.value_kind, value_scale: Number(row.value_scale) }]);
    const read = readScaleBarcode(row.sample, [layout]);
    if (!read.ok) {
      body = <span>{t(read.reason === "check_digit" ? "checkout.layouts.badCheckDigit" : "checkout.layouts.noMatch")}</span>;
    } else {
      const value = read.value_kind === "weight_g"
        ? `${read.value} g`
        : formatMoney(read.value, exponent, currency, locale);
      body = (
        <span>
          {t("checkout.layouts.itemCode")}: <span dir="ltr">{read.item_code}</span> · {value}
        </span>
      );
    }
  } catch {
    body = <span>{t("checkout.layouts.patternInvalid")}</span>;
  }
  return <p className="form-note" data-testid={`scale-preview-${index}`} aria-live="polite">{body}</p>;
}

function SettingsForm({ initial }: { initial: CheckoutSettings }) {
  const { t, i18n } = useTranslation();
  const { me } = useAuth();
  const qc = useQueryClient();
  const exponent = me?.store.currency_exponent ?? 2;
  const currency = me?.store.currency_code ?? "";
  const major = (minor: number) => formatMajor(minor, exponent);

  const [taxRounding, setTaxRounding] = useState(initial.tax_rounding);
  const [cashRounding, setCashRounding] = useState(major(initial.cash_rounding_minor));
  const [denoms, setDenoms] = useState(initial.denominations.map(major).join(", "));
  const [refund, setRefund] = useState(initial.refund_limit_minor === null ? "" : major(initial.refund_limit_minor));
  const [override, setOverride] = useState(String(initial.price_override_max_bp));
  const [idle, setIdle] = useState(String(initial.till_idle_lock_minutes));
  const [blind, setBlind] = useState(initial.blind_close);
  const [emailReceipts, setEmailReceipts] = useState(initial.receipt_email_enabled);
  const [header, setHeader] = useState<Record<string, string>>({ ...initial.receipt_header });
  const [tenders, setTenders] = useState<Tender[]>(initial.tenders.map((x) => ({ ...x, label: { ...x.label } })));
  const [layouts, setLayouts] = useState<LayoutRow[]>(
    initial.scale_layouts.map((l) => ({
      pattern: String(l.pattern ?? ""),
      value_kind: String(l.value_kind ?? "weight_g"),
      value_scale: String(l.value_scale ?? 1),
      sample: "",
    })),
  );
  const [loyaltyOn, setLoyaltyOn] = useState(initial.loyalty_enabled);
  const [loyalty, setLoyalty] = useState<Record<LoyaltyKey, string>>(() => ({
    earn_points: String(initial.earn_points),
    earn_per_minor: major(initial.earn_per_minor),
    redeem_points: String(initial.redeem_points),
    redeem_value_minor: major(initial.redeem_value_minor),
    min_redeem_points: String(initial.min_redeem_points),
    points_expiry_months: String(initial.points_expiry_months),
  }));
  const [cards, setCards] = useState<Record<CardKey, string>>(() => ({
    gift_card_min_load_minor: major(initial.gift_card_min_load_minor),
    gift_card_max_balance_minor: major(initial.gift_card_max_balance_minor),
    gift_card_expiry_months: String(initial.gift_card_expiry_months),
    store_credit_expiry_months: String(initial.store_credit_expiry_months),
  }));
  const [reload, setReload] = useState(initial.gift_card_reload);
  const [creditRefunds, setCreditRefunds] = useState(initial.store_credit_refunds);
  const [prefix, setPrefix] = useState(initial.markdown_prefix);
  const [markdownMax, setMarkdownMax] = useState(String(initial.markdown_max_bp));
  const [stickerSize, setStickerSize] = useState(initial.markdown_label_size);
  const [sheet, setSheet] = useState(initial.shelf_label_sheet);
  const [stock, setStock] = useState<Record<StockKey, string>>(() => ({
    expiry_alert_days: String(initial.expiry_alert_days),
    reorder_sales_days: String(initial.reorder_sales_days),
    reorder_cover_days: String(initial.reorder_cover_days),
  }));
  const [base, setBase] = useState(initial); // the values as last loaded or saved
  const [showErrors, setShowErrors] = useState(false);
  const [saved, setSaved] = useState(false);

  const mutation = useMutation({
    mutationFn: saveCheckoutSettings,
    onSuccess: (data) => {
      qc.setQueryData(settingsKey, data);
      setBase(data);
      setSaved(true);
    },
  });

  const moneyError = t("checkout.amountInvalid", { example: amountExample(exponent) });
  const wholeError = t("checkout.wholeInvalid");

  // What the form holds now, parsed; and only the fields that differ from `base`.
  const errors: Record<string, string> = {};
  const next: CheckoutSettingsPatch = {};
  const cashMinor = parseMoney(cashRounding, exponent);
  if (cashMinor === null) errors.cash = moneyError;
  else next.cash_rounding_minor = cashMinor;
  const denomList: number[] = [];
  for (const piece of denoms.split(/[,\s]+/).filter(Boolean)) {
    const v = parseMoney(piece, exponent);
    if (v === null) errors.denoms = moneyError;
    else denomList.push(v);
  }
  if (!errors.denoms) next.denominations = denomList;
  if (refund.trim() === "") next.refund_limit_minor = null;
  else {
    const v = parseMoney(refund, exponent);
    if (v === null) errors.refund = moneyError;
    else next.refund_limit_minor = v;
  }
  if (WHOLE.test(override.trim())) next.price_override_max_bp = Number(override);
  else errors.override = wholeError;
  if (WHOLE.test(idle.trim())) next.till_idle_lock_minutes = Number(idle);
  else errors.idle = wholeError;
  if (layouts.some((l) => !WHOLE.test(l.value_scale.trim()))) errors.layouts = wholeError;
  else {
    next.scale_layouts = layouts.map((l) => ({
      pattern: l.pattern.trim(),
      value_kind: l.value_kind,
      value_scale: Number(l.value_scale),
    }));
  }
  if (WHOLE.test(markdownMax.trim())) next.markdown_max_bp = Number(markdownMax);
  else errors.markdownMax = wholeError;
  next.loyalty_enabled = loyaltyOn;
  for (const [key, isMoney] of LOYALTY_FIELDS) {
    const text = loyalty[key].trim();
    const v = isMoney ? parseMoney(text, exponent) : WHOLE.test(text) ? Number(text) : null;
    if (v === null) errors[key] = isMoney ? moneyError : wholeError;
    else next[key] = v;
  }
  for (const [key, isMoney] of [...CARD_FIELDS, ["store_credit_expiry_months", false] as const]) {
    const text = cards[key].trim();
    const v = isMoney ? parseMoney(text, exponent) : WHOLE.test(text) ? Number(text) : null;
    if (v === null) errors[key] = isMoney ? moneyError : wholeError;
    else next[key] = v;
  }
  for (const [key, min, max] of STOCK_FIELDS) {
    const text = stock[key].trim();
    if (WHOLE.test(text) && Number(text) >= min && Number(text) <= max) next[key] = Number(text);
    else errors[key] = t("checkout.daysInvalid", { min, max });
  }
  next.gift_card_reload = reload;
  next.store_credit_refunds = creditRefunds;
  next.markdown_prefix = prefix.trim();
  next.markdown_label_size = stickerSize;
  next.shelf_label_sheet = sheet;
  next.tax_rounding = taxRounding;
  next.blind_close = blind;
  next.receipt_email_enabled = emailReceipts;
  next.tenders = tenders;
  next.receipt_header = Object.fromEntries(
    HEADER_KEYS.map((k) => [k, (header[k] ?? "").trim()] as const).filter(([, v]) => v !== ""),
  );

  const before: CheckoutSettingsPatch = {
    ...base,
    scale_layouts: base.scale_layouts.map((l) => ({ pattern: l.pattern, value_kind: l.value_kind, value_scale: l.value_scale ?? 1 })),
    receipt_header: Object.fromEntries(Object.entries(base.receipt_header).filter(([, v]) => v !== "")),
  };
  const patch: CheckoutSettingsPatch = {};
  for (const key of Object.keys(next) as (keyof CheckoutSettingsPatch)[]) {
    if (canonical(next[key]) !== canonical(before[key])) (patch as Record<string, unknown>)[key] = next[key];
  }
  const hasErrors = Object.keys(errors).length > 0;
  const shown = showErrors ? errors : {};
  // The server refuses a prefix that a scale layout uses: say so next to the prefix.
  const prefixClash = mutation.error instanceof ApiError && mutation.error.code === "markdown_prefix_clash";

  function submit(e: FormEvent) {
    e.preventDefault();
    setSaved(false);
    setShowErrors(true);
    if (hasErrors) return;
    mutation.mutate(patch); // only what changed: the server applies just the fields it is sent
  }

  const setTender = (i: number, patch: Partial<Tender>) =>
    setTenders((all) => all.map((x, j) => (j === i ? { ...x, ...patch } : x)));
  const setLayout = (i: number, patch: Partial<LayoutRow>) =>
    setLayouts((all) => all.map((x, j) => (j === i ? { ...x, ...patch } : x)));

  return (
    <form onSubmit={submit} noValidate aria-label={t("checkout.title")}>
      <fieldset className="panel">
        <legend>{t("checkout.money")}</legend>
        <Field label={t("checkout.taxRounding")}>
          {(p) => (
            <select {...p} value={taxRounding} onChange={(e) => setTaxRounding(e.target.value)}>
              <option value="half_up">{t("checkout.halfUp")}</option>
              <option value="half_even">{t("checkout.halfEven")}</option>
            </select>
          )}
        </Field>
        <Field label={t("checkout.cashRounding")} error={shown.cash}>
          {(p) => <input {...p} dir="ltr" inputMode="decimal" value={cashRounding} onChange={(e) => setCashRounding(e.target.value)} />}
        </Field>
        <Field label={t("checkout.denominations")} hint={t("checkout.denominationsHint")} error={shown.denoms}>
          {(p) => <input {...p} dir="ltr" inputMode="decimal" value={denoms} onChange={(e) => setDenoms(e.target.value)} />}
        </Field>
        <Field label={t("checkout.refundLimit")} hint={t("checkout.refundLimitHint")} error={shown.refund}>
          {(p) => <input {...p} dir="ltr" inputMode="decimal" value={refund} onChange={(e) => setRefund(e.target.value)} />}
        </Field>
        <Field label={t("checkout.priceOverride")} hint={t("checkout.priceOverrideHint")} error={shown.override}>
          {(p) => <input {...p} dir="ltr" inputMode="numeric" value={override} onChange={(e) => setOverride(e.target.value)} />}
        </Field>
        <Field label={t("checkout.idleLock")} error={shown.idle}>
          {(p) => <input {...p} dir="ltr" inputMode="numeric" value={idle} onChange={(e) => setIdle(e.target.value)} />}
        </Field>
        <label className="check">
          <input type="checkbox" checked={blind} onChange={(e) => setBlind(e.target.checked)} />
          {t("checkout.blindClose")}
        </label>
      </fieldset>

      <fieldset className="panel">
        <legend>{t("checkout.tenders")}</legend>
        {tenders.map((x, i) => {
          const n = i + 1;
          return (
            <div key={i} className="panel">
              <Field label={t("checkout.tenderCode", { n })}>
                {(p) => <input {...p} dir="ltr" readOnly={FIXED_KINDS.includes(x.kind)} value={x.code} onChange={(e) => setTender(i, { code: e.target.value })} />}
              </Field>
              <Field label={t("checkout.tenderKind", { n })}>
                {(p) => (
                  <select {...p} value={x.kind}
                    onChange={(e) => setTender(i, FIXED_KINDS.includes(e.target.value)
                      ? { kind: e.target.value, code: e.target.value, requires_reference: false } // the server's rule
                      : { kind: e.target.value })}>
                    <option value="cash">{t("checkout.kindCash")}</option>
                    <option value="recorded">{t("checkout.kindRecorded")}</option>
                    <option value="points">{t("checkout.kindPoints")}</option>
                    <option value="gift_card">{t("checkout.kindGiftCard")}</option>
                    <option value="store_credit">{t("checkout.kindStoreCredit")}</option>
                  </select>
                )}
              </Field>
              <Field label={t("checkout.tenderLabelEn", { n })}>
                {(p) => <input {...p} dir="auto" value={x.label.en ?? ""} onChange={(e) => setTender(i, { label: { ...x.label, en: e.target.value } })} />}
              </Field>
              <Field label={t("checkout.tenderLabelAr", { n })}>
                {(p) => <input {...p} dir="auto" value={x.label.ar ?? ""} onChange={(e) => setTender(i, { label: { ...x.label, ar: e.target.value } })} />}
              </Field>
              <label className="check">
                <input type="checkbox" checked={x.requires_reference ?? false} disabled={FIXED_KINDS.includes(x.kind)}
                  aria-label={t("checkout.tenderReference", { n })}
                  onChange={(e) => setTender(i, { requires_reference: e.target.checked })} />
                {t("checkout.requiresReference")}
              </label>
              <button type="button" className="btn" onClick={() => setTenders((all) => all.filter((_, j) => j !== i))}>
                {t("checkout.removeTender", { n })}
              </button>
            </div>
          );
        })}
        <button type="button" className="btn"
          onClick={() => setTenders((all) => [...all, { code: "", kind: "recorded", label: { en: "", ar: "" }, requires_reference: false }])}>
          {t("checkout.addTender")}
        </button>
      </fieldset>

      <fieldset className="panel">
        <legend>{t("checkout.loyalty")}</legend>
        <label className="check">
          <input type="checkbox" checked={loyaltyOn} onChange={(e) => setLoyaltyOn(e.target.checked)} />
          {t("checkout.loyaltyEnabled")}
        </label>
        {LOYALTY_FIELDS.map(([key, isMoney]) => (
          <Field key={key} label={t(`checkout.loyaltyFields.${key}`)} error={shown[key]}>
            {(p) => (
              <input {...p} dir="ltr" inputMode={isMoney ? "decimal" : "numeric"} value={loyalty[key]}
                onChange={(e) => setLoyalty((v) => ({ ...v, [key]: e.target.value }))} />
            )}
          </Field>
        ))}
      </fieldset>

      <fieldset className="panel">
        <legend>{t("checkout.giftCards")}</legend>
        {CARD_FIELDS.map(([key, isMoney]) => (
          <Field key={key} label={t(`checkout.cardFields.${key}`)} error={shown[key]}>
            {(p) => (
              <input {...p} dir="ltr" inputMode={isMoney ? "decimal" : "numeric"} value={cards[key]}
                onChange={(e) => setCards((v) => ({ ...v, [key]: e.target.value }))} />
            )}
          </Field>
        ))}
        <label className="check">
          <input type="checkbox" checked={reload} onChange={(e) => setReload(e.target.checked)} />
          {t("checkout.giftCardReload")}
        </label>
      </fieldset>

      <fieldset className="panel">
        <legend>{t("checkout.storeCredit")}</legend>
        <Field label={t("checkout.creditRefunds")}>
          {(p) => (
            <select {...p} value={creditRefunds} onChange={(e) => setCreditRefunds(e.target.value)}>
              {CREDIT_REFUNDS.map((v) => <option key={v} value={v}>{t(`checkout.creditRefundsOption.${v}`)}</option>)}
            </select>
          )}
        </Field>
        <Field label={t("checkout.cardFields.store_credit_expiry_months")} error={shown.store_credit_expiry_months}>
          {(p) => (
            <input {...p} dir="ltr" inputMode="numeric" value={cards.store_credit_expiry_months}
              onChange={(e) => setCards((v) => ({ ...v, store_credit_expiry_months: e.target.value }))} />
          )}
        </Field>
      </fieldset>

      <fieldset className="panel">
        <legend>{t("checkout.layoutsTitle")}</legend>
        <p className="form-note">{t("checkout.layoutsHint")}</p>
        {shown.layouts && <p role="alert" className="form-error">{shown.layouts}</p>}
        {layouts.map((l, i) => {
          const n = i + 1;
          return (
            <div key={i} className="panel">
              <Field label={t("checkout.layouts.pattern", { n })}>
                {(p) => <input {...p} dir="ltr" value={l.pattern} onChange={(e) => setLayout(i, { pattern: e.target.value })} />}
              </Field>
              <Field label={t("checkout.layouts.kind", { n })}>
                {(p) => (
                  <select {...p} value={l.value_kind} onChange={(e) => setLayout(i, { value_kind: e.target.value })}>
                    <option value="weight_g">{t("checkout.layouts.weight")}</option>
                    <option value="price_minor">{t("checkout.layouts.price")}</option>
                  </select>
                )}
              </Field>
              <Field label={t("checkout.layouts.scale", { n })}>
                {(p) => <input {...p} dir="ltr" inputMode="numeric" value={l.value_scale} onChange={(e) => setLayout(i, { value_scale: e.target.value })} />}
              </Field>
              <Field label={t("checkout.layouts.sample", { n })}>
                {(p) => <input {...p} dir="ltr" inputMode="numeric" value={l.sample} onChange={(e) => setLayout(i, { sample: e.target.value })} />}
              </Field>
              <Preview index={i} row={l} exponent={exponent} currency={currency} locale={i18n.language} />
              <button type="button" className="btn" onClick={() => setLayouts((all) => all.filter((_, j) => j !== i))}>
                {t("checkout.layouts.remove", { n })}
              </button>
            </div>
          );
        })}
        <button type="button" className="btn"
          onClick={() => setLayouts((all) => [...all, { pattern: "21IIIIIVVVVVC", value_kind: "weight_g", value_scale: "1", sample: "" }])}>
          {t("checkout.layouts.add")}
        </button>
      </fieldset>

      <fieldset className="panel">
        <legend>{t("checkout.receiptHeader")}</legend>
        {HEADER_KEYS.map((k) => (
          <Field key={k} label={t(`checkout.header.${k}`)}>
            {(p) => <input {...p} dir="auto" maxLength={200} value={header[k] ?? ""} onChange={(e) => setHeader((h) => ({ ...h, [k]: e.target.value }))} />}
          </Field>
        ))}
        <label className="check">
          <input type="checkbox" checked={emailReceipts} onChange={(e) => setEmailReceipts(e.target.checked)} />
          {t("checkout.emailReceipts")}
        </label>
      </fieldset>

      <fieldset className="panel">
        <legend>{t("checkout.labels")}</legend>
        <Field label={t("checkout.markdownPrefix")} hint={t("checkout.markdownPrefixHint")}
          error={prefixClash ? apiErrorText(mutation.error) : undefined}>
          {(p) => (
            <input {...p} dir="ltr" inputMode="numeric" maxLength={2} value={prefix}
              onChange={(e) => {
                setPrefix(e.target.value);
                if (prefixClash) mutation.reset();
              }} />
          )}
        </Field>
        <Field label={t("checkout.markdownMax")} hint={t("checkout.priceOverrideHint")} error={shown.markdownMax}>
          {(p) => <input {...p} dir="ltr" inputMode="numeric" value={markdownMax} onChange={(e) => setMarkdownMax(e.target.value)} />}
        </Field>
        <Field label={t("checkout.stickerSize")}>
          {(p) => (
            <select {...p} dir="ltr" value={stickerSize} onChange={(e) => setStickerSize(e.target.value)}>
              {STICKER_SIZES.map((s) => (
                <option key={s} value={s}>{t(`labels.size.${s}`)}</option>
              ))}
            </select>
          )}
        </Field>
        <Field label={t("checkout.shelfSheet")}>
          {(p) => (
            <select {...p} value={sheet} onChange={(e) => setSheet(e.target.value)}>
              {Object.keys(SHEETS).map((s) => (
                <option key={s} value={s}>{t(`labels.sheet.${s}`)}</option>
              ))}
            </select>
          )}
        </Field>
      </fieldset>

      <fieldset className="panel">
        <legend>{t("checkout.stock")}</legend>
        {STOCK_FIELDS.map(([key]) => (
          <Field key={key} label={t(`checkout.stockFields.${key}`)} hint={t(`checkout.stockHints.${key}`)} error={shown[key]}>
            {(p) => (
              <input {...p} dir="ltr" inputMode="numeric" value={stock[key]}
                onChange={(e) => setStock((v) => ({ ...v, [key]: e.target.value }))} />
            )}
          </Field>
        ))}
      </fieldset>

      {mutation.isError && !prefixClash && <p role="alert" className="form-error">{apiErrorText(mutation.error)}</p>}
      {saved && <p role="status" className="form-note">{t("checkout.saved")}</p>}
      <button type="submit" className="btn btn--primary"
        disabled={mutation.isPending || (!hasErrors && Object.keys(patch).length === 0)}>
        {mutation.isPending ? t("checkout.saving") : t("checkout.save")}
      </button>
    </form>
  );
}

export function CheckoutSettingsPage() {
  const { t } = useTranslation();
  const settings = useCheckoutSettings();
  return (
    <section aria-labelledby="checkout-title">
      <h1 id="checkout-title">{t("checkout.title")}</h1>
      {settings.isPending && <p role="status">{t("checkout.loading")}</p>}
      {settings.isError && <p role="alert" className="form-error">{apiErrorText(settings.error)}</p>}
      {settings.isSuccess && <SettingsForm initial={settings.data} />}
    </section>
  );
}
