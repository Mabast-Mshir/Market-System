import { useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch } from "../../api/client";
import type { components } from "../../api/schema";
import { useAuth } from "../../app/auth";
import { Dialog } from "../../components/Dialog";
import { apiErrorText } from "../../lib/errors";
import { amountExample, formatMajor, parseMoney } from "../../lib/format";
import { useDebounced } from "../../lib/useDebounced";
import { storeLocalInput, storeLocalToIso } from "../reports/storeTime";
import { useCheckoutSettings } from "../tills/api";
import { looksLikeCardNumber } from "../till/payRules";
import { isUnknownOutcome } from "../till/useScanQueue";
import { displayName, type Product, type ProductPage } from "../products/types";
import { dropManualSaleKey, manualSaleKey, parkManualSale, pendingManualSale } from "./manualSaleKey";

type SaleOut = components["schemas"]["SaleOut"];
type ManualSaleBody = components["schemas"]["ManualSaleBody"];

/** The server's effective note limit (the body schema allows more, the service enforces this). */
export const NOTE_MAX = 500;
const MAX_LINES = 200;
const MAX_TENDERS = 10;

type Line = { product: Product; qty: string; price: string };
type TenderRow = { method: string; amount: string; reference: string };

/** "1.250" kg -> 1250 g. Whole pieces for an `each` product. Null if not exact. */
export function parseQuantity(text: string, unit: "each" | "weight"): number | null {
  const m = /^([0-9]+)(?:\.([0-9]+))?$/.exec(text.trim());
  if (!m) return null;
  const frac = m[2] ?? "";
  if (unit === "each" ? frac !== "" : frac.length > 3) return null;
  const q = unit === "each" ? Number(m[1]) : Number(m[1] + frac.padEnd(3, "0"));
  return Number.isSafeInteger(q) && q > 0 ? q : null;
}

function ProductPicker({ onPick, onClose }: { onPick: (p: Product) => void; onClose: () => void }) {
  const { t, i18n } = useTranslation();
  const { me } = useAuth();
  const [text, setText] = useState("");
  const term = useDebounced(text.trim(), 250);
  const results = useQuery({
    queryKey: ["manual", "products", term],
    enabled: term !== "",
    queryFn: () => apiFetch<ProductPage>(`/api/products?${new URLSearchParams({ search: term, limit: "20", status: "active" })}`),
  });
  return (
    <Dialog title={t("manual.search.title")} onClose={onClose}>
      <div className="field">
        <label htmlFor="manual-search">{t("manual.search.label")}</label>
        <input id="manual-search" type="search" data-autofocus dir="auto" autoComplete="off" value={text}
          onChange={(e) => setText(e.target.value)} />
      </div>
      {results.isError && <p role="alert" className="form-error">{apiErrorText(results.error)}</p>}
      {term !== "" && results.data?.items.length === 0 && <p>{t("manual.search.none")}</p>}
      <ul className="sell-results">
        {term !== "" && results.data?.items.map((p) => (
          <li key={p.id}>
            <button type="button" className="btn" onClick={() => onPick(p)}>
              <span dir="auto">{displayName(p.name, i18n.language)}</span>{" "}
              <bdi dir="ltr">{p.sku}</bdi>{" "}
              {p.current_price_minor !== null && me && (
                <bdi dir="ltr">{formatMajor(p.current_price_minor, me.store.currency_exponent)}</bdi>
              )}
            </button>
          </li>
        ))}
      </ul>
      <div className="toolbar"><button type="button" className="btn" onClick={onClose}>{t("manual.cancel")}</button></div>
    </Dialog>
  );
}

export function ManualSalePage() {
  const { t, i18n } = useTranslation();
  const { me } = useAuth();
  const store = me!.store;
  const exponent = store.currency_exponent;
  const settings = useCheckoutSettings();
  const [when, setWhen] = useState(() => storeLocalInput(new Date(), store.timezone));
  const [lines, setLines] = useState<Line[]>([]);
  const [tenders, setTenders] = useState<TenderRow[]>([{ method: "", amount: "", reference: "" }]);
  const [note, setNote] = useState("");
  const [picking, setPicking] = useState(false);
  const [showErrors, setShowErrors] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // The body whose outcome is unknown. While it is set the form is locked and only Retry is offered.
  const [pending, setPending] = useState<ManualSaleBody | null>(() => pendingManualSale());
  const [done, setDone] = useState<SaleOut | null>(null);

  // No member and no card scan on a manual sale: the server refuses points, gift card and store credit.
  const tenderConf = (settings.data?.tenders ?? []).filter((x) => !["points", "gift_card", "store_credit"].includes(x.kind));
  const methodOf = (r: TenderRow) => r.method || tenderConf[0]?.code || "";
  const label = (code: string) => {
    const c = tenderConf.find((x) => x.code === code);
    return c ? c.label[i18n.language] ?? c.label.en ?? code : code;
  };

  // What the form holds, parsed. Nothing is sent unless every part is valid.
  const iso = storeLocalToIso(when, store.timezone);
  const problems: string[] = [];
  const bodyLines = lines.map((l) => {
    const q = parseQuantity(l.qty, l.product.unit_type);
    const p = parseMoney(l.price, exponent);
    if (q === null || p === null || p < 1) problems.push("line");
    return { product_id: l.product.id, quantity: q ?? 0, unit_price_minor: p ?? 0 };
  });
  const bodyTenders = tenders.map((r) => {
    const a = parseMoney(r.amount, exponent);
    const method = methodOf(r);
    const conf = tenderConf.find((x) => x.code === method);
    if (a === null || a < 1 || !conf) problems.push("tender");
    if (conf?.requires_reference && r.reference.trim() === "") problems.push("reference");
    if (looksLikeCardNumber(r.reference)) problems.push("card");
    return { method, amount_minor: a ?? 0, ...(r.reference.trim() ? { reference: r.reference.trim() } : {}) };
  });
  const noteText = note.trim();
  const noteCard = looksLikeCardNumber(note);
  if (iso === null) problems.push("when");
  if (lines.length === 0) problems.push("noLines");
  if (noteText === "" || noteText.length > NOTE_MAX || noteCard) problems.push("note");

  async function send(body: ManualSaleBody) {
    setBusy(true);
    setError(null);
    try {
      const sale = await apiFetch<SaleOut>("/api/sales/manual", { method: "POST", json: body });
      dropManualSaleKey();
      setPending(null);
      setDone(sale);
    } catch (err) {
      if (isUnknownOutcome(err)) {
        // The sale may be recorded: only this exact body (it carries the key) may be sent again.
        parkManualSale(body);
        setPending(body);
      } else {
        dropManualSaleKey();
        setPending(null);
      }
      setError(apiErrorText(err));
    } finally {
      setBusy(false);
    }
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    if (pending) return void send(pending);
    setShowErrors(true);
    if (problems.length > 0 || busy) return;
    void send({
      idempotency_key: manualSaleKey(),
      occurred_at: iso!,
      lines: bodyLines,
      tenders: bodyTenders,
      note: noteText,
    });
  }

  function reset() {
    setDone(null);
    setLines([]);
    setTenders([{ method: "", amount: "", reference: "" }]);
    setNote("");
    setShowErrors(false);
    setPending(null);
    setWhen(storeLocalInput(new Date(), store.timezone));
  }

  if (done) {
    return (
      <div>
        <h1>{t("manual.title")}</h1>
        <p role="status">
          {t("manual.saved")} <strong><bdi dir="ltr" data-testid="manual-code">{done.receipt_code}</bdi></strong>
        </p>
        <button type="button" className="btn" onClick={reset}>{t("manual.another")}</button>
      </div>
    );
  }

  const restored = pending !== null && lines.length === 0; // a remount: the typed form is gone, the parked body is not
  if (restored) {
    return (
      <form onSubmit={submit}>
        <h1>{t("manual.title")}</h1>
        <p role="status" className="form-note">{t("manual.unknownOutcome")}</p>
        <fieldset disabled>
          <div className="field">
            <label htmlFor="manual-note-locked">{t("manual.note")}</label>
            <textarea id="manual-note-locked" dir="auto" rows={3} value={pending.note} readOnly />
          </div>
        </fieldset>
        {error && <p role="alert" className="form-error">{error}</p>}
        <button type="submit" className="btn btn--primary" disabled={busy}>{busy ? t("manual.saving") : t("manual.retry")}</button>
      </form>
    );
  }

  const moneyError = t("manual.amountInvalid", { example: amountExample(exponent) });
  return (
    <form onSubmit={submit} noValidate>
      <div className="toolbar">
        <h1>{t("manual.title")}</h1>
      </div>
      <p className="form-note">
        {t("manual.help", { tz: store.timezone })}{" "}
        <code dir="ltr">docs/operations/manual-sale-procedure.md</code>
      </p>
      <fieldset disabled={pending !== null} className="manual__fields">
      <div className="field">
        <label htmlFor="manual-when">{t("manual.when", { tz: store.timezone })}</label>
        <input id="manual-when" type="datetime-local" value={when} onChange={(e) => setWhen(e.target.value)}
          aria-invalid={showErrors && iso === null ? true : undefined} />
        {showErrors && iso === null && <span className="field__error">{t("manual.whenInvalid")}</span>}
      </div>

      <h2>{t("manual.lines")}</h2>
      {showErrors && lines.length === 0 && <p role="alert" className="form-error">{t("manual.noLines")}</p>}
      {lines.length > 0 && (
        <div className="table-scroll">
          <table className="table">
            <thead><tr>
              <th>{t("manual.product")}</th><th>{t("manual.qty")}</th><th>{t("manual.price")}</th><th />
            </tr></thead>
            <tbody>
              {lines.map((l, i) => {
                const weight = l.product.unit_type === "weight";
                const badQty = showErrors && parseQuantity(l.qty, l.product.unit_type) === null;
                const price = parseMoney(l.price, exponent);
                const badPrice = showErrors && (price === null || price < 1);
                const set = (patch: Partial<Line>) => setLines(lines.map((x, j) => (j === i ? { ...x, ...patch } : x)));
                return (
                  <tr key={i}>
                    <td><span dir="auto">{displayName(l.product.name, i18n.language)}</span> <bdi dir="ltr">{l.product.sku}</bdi></td>
                    <td>
                      <input aria-label={t(weight ? "manual.kg" : "manual.qty")} inputMode="decimal" dir="ltr" value={l.qty}
                        aria-invalid={badQty ? true : undefined} onChange={(e) => set({ qty: e.target.value })} />
                      {badQty && <span className="field__error">{t(weight ? "manual.kgInvalid" : "manual.qtyInvalid")}</span>}
                    </td>
                    <td>
                      <input aria-label={t(weight ? "manual.pricePerKg" : "manual.price")} inputMode="decimal" dir="ltr"
                        value={l.price} aria-invalid={badPrice ? true : undefined} onChange={(e) => set({ price: e.target.value })} />
                      {badPrice && <span className="field__error">{moneyError}</span>}
                    </td>
                    <td>
                      <button type="button" className="btn btn--quiet" onClick={() => setLines(lines.filter((_, j) => j !== i))}>
                        {t("manual.remove")}
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      <button type="button" className="btn" disabled={lines.length >= MAX_LINES} onClick={() => setPicking(true)}>
        {t("manual.addLine")}
      </button>
      {picking && (
        <ProductPicker
          onClose={() => setPicking(false)}
          onPick={(p) => {
            setLines([...lines, {
              product: p,
              qty: p.unit_type === "weight" ? "" : "1",
              price: p.current_price_minor === null ? "" : formatMajor(p.current_price_minor, exponent),
            }]);
            setPicking(false);
          }}
        />
      )}

      <h2>{t("manual.tenders")}</h2>
      {settings.isError && <p role="alert" className="form-error">{apiErrorText(settings.error)}</p>}
      {tenders.map((r, i) => {
        const method = methodOf(r);
        const conf = tenderConf.find((x) => x.code === method);
        const a = parseMoney(r.amount, exponent);
        const set = (patch: Partial<TenderRow>) => setTenders(tenders.map((x, j) => (j === i ? { ...x, ...patch } : x)));
        const card = looksLikeCardNumber(r.reference);
        return (
          <div className="toolbar" key={i}>
            <div className="field">
              <label htmlFor={`t-method-${i}`}>{t("manual.method")}</label>
              <select id={`t-method-${i}`} value={method} onChange={(e) => set({ method: e.target.value })}>
                {tenderConf.map((c) => <option key={c.code} value={c.code}>{label(c.code)}</option>)}
              </select>
            </div>
            <div className="field">
              <label htmlFor={`t-amount-${i}`}>{t("manual.amount")}</label>
              <input id={`t-amount-${i}`} inputMode="decimal" dir="ltr" value={r.amount}
                aria-invalid={showErrors && (a === null || a < 1) ? true : undefined}
                onChange={(e) => set({ amount: e.target.value })} />
              {showErrors && (a === null || a < 1) && <span className="field__error">{moneyError}</span>}
            </div>
            {conf && conf.kind !== "cash" && (
              <div className="field">
                <label htmlFor={`t-ref-${i}`}>{t("manual.reference")}</label>
                <input id={`t-ref-${i}`} dir="ltr" maxLength={40} autoComplete="off" value={r.reference}
                  aria-invalid={card || (showErrors && conf.requires_reference && r.reference.trim() === "") ? true : undefined}
                  onChange={(e) => set({ reference: e.target.value })} />
                {card && <span role="alert" className="field__error">{t("manual.cardNumber")}</span>}
                {!card && showErrors && conf.requires_reference && r.reference.trim() === "" && (
                  <span className="field__error">{t("manual.referenceRequired")}</span>
                )}
              </div>
            )}
            <button type="button" className="btn btn--quiet" disabled={tenders.length === 1}
              onClick={() => setTenders(tenders.filter((_, j) => j !== i))}>
              {t("manual.remove")}
            </button>
          </div>
        );
      })}
      <button type="button" className="btn" disabled={tenders.length >= MAX_TENDERS}
        onClick={() => setTenders([...tenders, { method: "", amount: "", reference: "" }])}>
        {t("manual.addTender")}
      </button>

      <div className="field">
        <label htmlFor="manual-note">{t("manual.note")}</label>
        <textarea id="manual-note" dir="auto" rows={3} value={note} onChange={(e) => setNote(e.target.value)}
          aria-invalid={noteCard || (showErrors && (noteText === "" || noteText.length > NOTE_MAX)) ? true : undefined} />
        <span className="field__hint">{t("manual.noteHint", { max: NOTE_MAX })}</span>
        {noteCard && <span role="alert" className="field__error">{t("manual.cardNumber")}</span>}
        {!noteCard && showErrors && noteText === "" && <span className="field__error">{t("manual.noteRequired")}</span>}
        {showErrors && noteText.length > NOTE_MAX && <span className="field__error">{t("manual.noteTooLong", { max: NOTE_MAX })}</span>}
      </div>

      </fieldset>

      {error && <p role="alert" className="form-error">{error}</p>}
      {pending && <p role="status" className="form-note">{t("manual.unknownOutcome")}</p>}
      <button type="submit" className="btn btn--primary" disabled={busy}>
        {busy ? t("manual.saving") : pending ? t("manual.retry") : t("manual.save")}
      </button>
    </form>
  );
}
