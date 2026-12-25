import { useMutation } from "@tanstack/react-query";
import { useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { ApiError, ApprovalCancelled, withApproval } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { alreadyRecorded } from "../../lib/alreadyRecorded";
import { apiErrorText } from "../../lib/errors";
import { formatQuantity } from "../../lib/format";
import { useDebounced } from "../../lib/useDebounced";
import { displayName, type Product } from "../products/types";
import { useProductSearch } from "../products/useProductSearch";
import { useTillSettings } from "./api";
import { createReturn, fetchReturnable, findSaleByReceipt, printReturnReceipt, type RefundLimits, type ReturnBody, type ReturnOut, type SaleOut } from "./checkoutApi";
import { looksLikeCardNumber } from "./payRules";
import { printDoc } from "./printDoc";
import { returnKeys } from "./returnKey";
import { isUnknownOutcome } from "../../lib/outcome";
import { useFormKeys } from "../../lib/requestKeys";
import { useTillMoney, useTillSession } from "./useTillSession";
import { parseKgUnbounded } from "./weight";

type Disposition = "sellable" | "waste";
type Unit = "each" | "weight";
/** One line to return: a sale line (with a receipt) or a product (without). `remaining` is the server's. */
type Row = { id: string; saleLineId?: string; productId?: string; name: string; unit: Unit; sold?: number; remaining: number | null; qty: string; disposition: Disposition };
type Phase = "edit" | "sending" | "unknown" | "done";

const REASON_MAX = 200;
const REFERENCE_MAX = 40;
/** Payments that hold value in the shop: refunded the way they were paid, else cash with approval. */
const CREDIT_KINDS = ["gift_card", "store_credit", "points"];
/** Refusals that mean the money cannot go back on the card. */
const CARD_UNUSABLE = ["stored_value_blocked", "stored_value_expired"];

/** What the cashier typed as a quantity: "" is none; whole items, or kg (3 decimals) for weighed lines. null is invalid. */
export function parseReturnQty(text: string, unit: Unit): number | null {
  const s = text.trim();
  if (s === "") return 0;
  if (unit === "each") return /^[0-9]{1,5}$/.test(s) ? Number(s) : null;
  return parseKgUnbounded(s);
}

type Attempt = { core: Omit<ReturnBody, "idempotency_key" | "approval">; permission: string };

/**
 * Takes goods back: by receipt or without one. A sale paid by gift card, store credit or points
 * goes back that way first; the server's limits say how much, and more than the rest in cash or to a
 * bank card needs a supervisor.
 */
export function ReturnsScreen({ onClose }: { onClose: () => void }) {
  const { t, i18n } = useTranslation();
  const money = useTillMoney();
  const settings = useTillSettings(true);
  const tenders = settings.data?.tenders ?? [];
  const cashTender = tenders.find((x) => x.kind === "cash");

  const [noReceipt, setNoReceipt] = useState(false);
  const [code, setCode] = useState("");
  const [sale, setSale] = useState<SaleOut | null>(null);
  const saleShown = useRef<string | null>(null); // the sale a late refresh must still belong to
  const [limits, setLimits] = useState<RefundLimits | null>(null);
  const [rows, setRows] = useState<Row[]>([]);
  const [method, setMethod] = useState("");
  const [reference, setReference] = useState("");
  // The gift card a refund goes back to: a secret, so it is cleared once the server answers.
  const [cardCode, setCardCode] = useState("");
  const [reason, setReason] = useState("");
  const [phase, setPhase] = useState<Phase>("edit");
  const keys = useFormKeys(returnKeys);
  const { user } = useTillSession();
  /** The refund being sent or left unanswered: Retry repeats exactly this. It may hold a card's code. */
  const sent = useRef<Attempt | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ReturnOut | null>(null);
  const [printNote, setPrintNote] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const term = useDebounced(search.trim(), 250);

  const lookup = useMutation({
    gcTime: 0,
    mutationFn: async (receipt: string) => {
      const found = await findSaleByReceipt(receipt);
      return { found, returnable: await fetchReturnable(found.id) };
    },
  });
  const submitReturn = useMutation({
    gcTime: 0,
    mutationFn: (v: Attempt & { key: string }) =>
      withApproval((approval) => createReturn({ idempotency_key: v.key, ...v.core, approval }), v.permission),
  });
  const products = useProductSearch(term, { enabled: noReceipt });

  const locked = phase !== "edit";
  const fmtQty = (n: number, unit: Unit) => (unit === "weight" ? formatQuantity(n / 1000, "weight", i18n.language) : formatQuantity(n, "each", i18n.language));
  const tenderLabel = (c: string) => {
    const x = tenders.find((v) => v.code === c);
    return x ? x.label[i18n.language] ?? x.label.en ?? Object.values(x.label)[0] ?? c : c;
  };

  // Methods: cash always; with a receipt also each non-cash tender the sale was paid with, if it
  // can still take a refund. A new store credit note may also be allowed by the store's setting.
  const creditRule = settings.data?.store_credit_refunds;
  const creditAllowed = creditRule === "always" || ((noReceipt || !sale) && creditRule === "no_receipt");
  const creditTender = creditAllowed ? tenders.find((x) => x.kind === "store_credit") : undefined;
  const used = noReceipt || !sale ? [] : [...new Set(sale.payments.filter((p) => !p.is_cash).map((p) => p.method))];
  const openCredit = noReceipt || !sale ? [] : (limits?.methods ?? []);
  const isOpen = (c: string) => !CREDIT_KINDS.includes(c) || openCredit.some((m) => m.method === c);
  const closed = used.filter((c) => !isOpen(c));
  const methods = [
    ...new Set([
      ...(cashTender ? [cashTender.code] : []),
      ...used.filter((c) => isOpen(c) && tenders.some((x) => x.code === c)),
      ...(creditTender ? [creditTender.code] : []),
    ]),
  ];
  // The way the sale was paid comes first (the owner's rule), else cash.
  const preselected = openCredit.find((m) => methods.includes(m.method))?.method ?? methods[0] ?? "";
  const methodCode = methods.includes(method) ? method : preselected;
  const methodConf = tenders.find((x) => x.code === methodCode);
  const methodIsCash = methodConf?.kind === "cash";
  const needsCard = methodConf?.kind === "gift_card";
  // Cash, points and card refunds have no reference of the cashier's (the server writes its own).
  const needsReference = !methodIsCash && !["points", "gift_card", "store_credit"].includes(methodConf?.kind ?? "");

  // null: the sale used no gift card, store credit or points, so there is nothing to show
  const sharedMax = noReceipt || !sale ? null : (limits?.non_credit_max_minor ?? null);
  // Cash and the recorded methods of the sale (bank card) share that one limit.
  const sharedLabel = [cashTender?.code ?? "cash", ...used.filter((c) => !CREDIT_KINDS.includes(c))].map(tenderLabel).join(" + ");

  function chooseMethod(c: string) {
    setMethod(c);
    setCardCode("");
    const paid = sale?.payments.find((p) => !p.is_cash && p.method === c);
    setReference(paid?.reference ?? "");
  }

  const checked = rows.map((r) => {
    const n = parseReturnQty(r.qty, r.unit);
    let problem: string | null = null;
    if (n === null) problem = t("till.returns.qtyInvalid");
    else if (r.remaining !== null && n > r.remaining) problem = t("till.returns.over", { left: fmtQty(r.remaining, r.unit) });
    return { row: r, n: n ?? 0, problem };
  });
  const firstProblem = checked.find((c) => c.problem)?.problem ?? null;
  const chosen = checked.filter((c) => c.n > 0);
  const refText = reference.trim();
  const refIsCard = needsReference && looksLikeCardNumber(reference);
  const refBad = needsReference && (refText.length > REFERENCE_MAX || /[\u0000-\u001f\u007f]/.test(reference));
  const refMissing = needsReference && methodConf?.requires_reference === true && refText === "";
  const reasonText = reason.trim();
  const reasonBad = reasonText.length > REASON_MAX || (noReceipt && reasonText === "");
  const canSubmit = phase === "edit" && chosen.length > 0 && !firstProblem && methodCode !== "" && !refIsCard && !refBad && !refMissing && !reasonBad && !(needsCard && cardCode.trim() === "");

  function reset(toNoReceipt: boolean) {
    setNoReceipt(toNoReceipt);
    saleShown.current = null;
    setSale(null);
    setLimits(null);
    setRows([]);
    setMethod("");
    setReference("");
    setCardCode("");
    setReason("");
    setError(null);
    setSearch("");
  }

  async function find(e: FormEvent) {
    e.preventDefault();
    const receipt = code.trim();
    if (receipt === "" || lookup.isPending) return;
    setError(null);
    try {
      const { found, returnable } = await lookup.mutateAsync(receipt);
      setSale(found);
      saleShown.current = found.id;
      setLimits(returnable.refund_limits);
      setMethod("");
      setReference("");
      setCardCode("");
      setRows(
        returnable.lines.map((l) => ({
          id: l.line.id,
          saleLineId: l.line.id,
          name: displayName(l.line.name as Record<string, string>, i18n.language),
          unit: l.line.unit_type as Unit,
          sold: l.line.quantity,
          remaining: l.remaining_quantity,
          qty: "",
          disposition: "sellable",
        })),
      );
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return;
      saleShown.current = null;
      setSale(null);
      setLimits(null);
      setRows([]);
      setError(apiErrorText(err));
    } finally {
      lookup.reset(); // a credit note may be scanned here: drop the code from the mutation's state
    }
  }

  /** Another till may have refunded part of the sale: read what is left again, keep what was typed. */
  async function refresh(saleId: string) {
    try {
      const now = await fetchReturnable(saleId);
      if (saleShown.current !== saleId) return;
      setLimits(now.refund_limits);
      const left = new Map(now.lines.map((l) => [l.line.id, l.remaining_quantity]));
      setRows((list) => list.map((r) => ({ ...r, remaining: left.get(r.id) ?? r.remaining })));
    } catch {
      // the figures shown stay; the server checks the refund again anyway
    }
  }

  function addProduct(p: Product) {
    setRows((list) =>
      list.some((r) => r.productId === p.id)
        ? list
        : [...list, { id: p.id, productId: p.id, name: displayName(p.name, i18n.language), unit: p.unit_type, remaining: null, qty: p.unit_type === "each" ? "1" : "", disposition: "sellable" }],
    );
  }
  const patch = (id: string, change: Partial<Row>) => setRows((list) => list.map((r) => (r.id === id ? { ...r, ...change } : r)));

  function fromScreen(): Attempt {
    const core: Attempt["core"] = {
      ...(noReceipt || !sale ? {} : { sale_id: sale.id }),
      lines: chosen.map((c) => ({
        ...(c.row.saleLineId ? { sale_line_id: c.row.saleLineId } : { product_id: c.row.productId }),
        quantity: c.n,
        disposition: c.row.disposition,
      })),
      method: methodCode,
      ...(needsReference && refText !== "" ? { reference: refText } : {}),
      ...(needsCard ? { code: cardCode.trim() } : {}),
      ...(reasonText !== "" ? { reason: reasonText } : {}),
    };
    return { core, permission: noReceipt ? "refunds.no_receipt" : "refunds.issue" };
  }

  async function submit() {
    const retry = phase === "unknown" ? sent.current : null;
    if (!canSubmit && !retry) return;
    const attempt = retry ?? fromScreen();
    sent.current = attempt;
    const { core } = attempt;
    const sig = JSON.stringify(core);
    const key = keys.send(sig); // same request, same key, even after a close and reopen
    setError(null);
    setPhase("sending");
    try {
      const ret = await submitReturn.mutateAsync({ key, ...attempt });
      keys.recorded(sig);
      sent.current = null;
      submitReturn.reset(); // drop the card code from the mutation's state
      setCardCode("");
      setResult(ret);
      setPhase("done");
      await printSlip(ret.id);
    } catch (err) {
      if (isUnknownOutcome(err)) {
        keys.unanswered(sig); // kept even across a sign-out
        setPhase("unknown");
        setError(t("till.returns.unknown"));
        return;
      }
      // Refused, so nothing was paid: forget the key and the card code in its slot. A key whose
      // earlier attempt went unanswered is kept, as that one may still have been paid; not one
      // that the server knows from another refund, because then this refund was never recorded.
      const conflict = err instanceof ApiError && err.code === "idempotency_conflict";
      if (conflict) keys.recorded(sig);
      else keys.refused(sig);
      sent.current = null;
      if (err instanceof ApprovalCancelled || (err instanceof ApiError && err.status === 401)) {
        setPhase("edit");
        if (err instanceof ApprovalCancelled && core.sale_id) void refresh(core.sale_id);
        return;
      }
      submitReturn.reset();
      setCardCode("");
      setPhase("edit");
      const useCash = err instanceof ApiError && CARD_UNUSABLE.includes(err.code);
      if (err instanceof ApiError && err.code === "refund_over_tender" && core.sale_id) void refresh(core.sale_id);
      if (conflict) setError(t("till.returns.otherRefund"));
      else setError(useCash ? `${apiErrorText(err)}. ${t("till.returns.useCash")}` : apiErrorText(err));
    }
  }

  /** The receipt is the only place a new credit note's code appears, so it can be asked for again. */
  async function printSlip(returnId: string) {
    setPrintNote(null);
    try {
      printDoc(await printReturnReceipt(returnId));
    } catch (e) {
      if (e instanceof ApprovalCancelled) return;
      setPrintNote(`${t("till.returns.printFailed")} ${e instanceof ApiError ? apiErrorText(e) : ""}`.trim());
    }
  }

  if (phase === "done" && result) {
    return (
      <Dialog title={t("till.returns.title")} onClose={onClose}>
        <div className="till-dialog">
          <p role="status">{result.replayed_at ? alreadyRecorded(result.replayed_at, user?.store.timezone ?? "UTC") : t("till.returns.done")}</p>
          <div className="pay-figure">
            <span className="pay-figure__label">{t("till.returns.refunded")}</span>
            <strong data-testid="return-refund" className="pay-figure--large" dir="ltr">{money(result.refund_minor)}</strong>
          </div>
          {printNote && <p role="alert" className="form-error">{printNote}</p>}
          <div className="toolbar">
            {tenders.some((x) => x.code === result.method && x.kind === "store_credit") && (
              <button type="button" className="btn till-btn" onClick={() => void printSlip(result.id)}>{t("till.returns.printAgain")}</button>
            )}
            <button type="button" data-autofocus className="btn btn--primary till-btn" onClick={onClose}>{t("till.pay.done")}</button>
          </div>
        </div>
      </Dialog>
    );
  }

  const showTable = noReceipt ? rows.length > 0 : sale !== null;
  return (
    <Dialog title={t("till.returns.title")} onClose={() => (phase === "sending" || phase === "unknown" ? undefined : onClose())}>
      <div className="till-dialog till-dialog--wide returns">
        <div className="toolbar">
          <button type="button" className="btn till-btn" disabled={locked} aria-pressed={noReceipt} onClick={() => reset(!noReceipt)}>
            {noReceipt ? t("till.returns.withReceipt") : t("till.returns.noReceipt")}
          </button>
        </div>

        {!noReceipt && (
          <form onSubmit={find} className="returns-find">
            <Field label={t("till.returns.code")}>
              {(p) => (
                <input {...p} data-autofocus autoComplete="off" spellCheck={false} dir="ltr" disabled={locked} value={code} onChange={(e) => setCode(e.target.value)} />
              )}
            </Field>
            <button type="submit" className="btn till-btn" disabled={locked || code.trim() === "" || lookup.isPending}>{t("till.returns.find")}</button>
          </form>
        )}

        {noReceipt && (
          <div className="returns-search">
            <Field label={t("till.sell.search.label")}>
              {(p) => <input {...p} type="search" data-autofocus dir="auto" autoComplete="off" disabled={locked} value={search} onChange={(e) => setSearch(e.target.value)} />}
            </Field>
            {products.isError && <p role="alert" className="form-error">{apiErrorText(products.error)}</p>}
            <ul className="sell-results">
              {term !== "" && products.data?.items.map((p) => (
                <li key={p.id}>
                  <button type="button" className="btn till-btn sell-results__item" disabled={locked} onClick={() => addProduct(p)}>
                    <span>{displayName(p.name, i18n.language)}</span>
                    <span dir="ltr" className="sell-results__meta">{p.sku}</span>
                  </button>
                </li>
              ))}
            </ul>
          </div>
        )}

        {showTable && (
          <table className="sell-table returns-table" aria-label={noReceipt ? t("till.returns.itemsToReturn") : t("till.returns.sold")}>
            <thead>
              <tr>
                <th scope="col">{t("till.sell.col.item")}</th>
                {!noReceipt && <th scope="col" className="num">{t("till.returns.soldQty")}</th>}
                {!noReceipt && <th scope="col" className="num">{t("till.returns.leftCol")}</th>}
                <th scope="col">{t("till.returns.returnQty")}</th>
                <th scope="col">{t("till.returns.disposition")}</th>
                {noReceipt && <th scope="col"><span className="sr-only">{t("till.returns.removeCol")}</span></th>}
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.id}>
                  <td dir="auto">{r.name}</td>
                  {!noReceipt && <td className="num"><bdi dir="ltr">{fmtQty(r.sold ?? 0, r.unit)}</bdi></td>}
                  {!noReceipt && <td className="num"><span>{t("till.returns.left", { amount: fmtQty(r.remaining ?? 0, r.unit) })}</span></td>}
                  <td>
                    <input
                      aria-label={t("till.returns.qtyLabel", { name: r.name })}
                      inputMode={r.unit === "weight" ? "decimal" : "numeric"}
                      autoComplete="off"
                      dir="ltr"
                      className="returns-qty"
                      disabled={locked || r.remaining === 0}
                      value={r.qty}
                      placeholder={r.unit === "weight" ? t("till.returns.kg") : ""}
                      onChange={(e) => patch(r.id, { qty: e.target.value })}
                    />
                    {!noReceipt && r.remaining !== null && r.remaining > 0 && (
                      <button type="button" className="btn till-btn" disabled={locked}
                        onClick={() => patch(r.id, { qty: r.unit === "weight" ? (r.remaining! / 1000).toFixed(3) : String(r.remaining) })}>
                        {t("till.returns.all")}
                      </button>
                    )}
                  </td>
                  <td>
                    <select aria-label={t("till.returns.dispositionLabel", { name: r.name })} disabled={locked} value={r.disposition}
                      onChange={(e) => patch(r.id, { disposition: e.target.value as Disposition })}>
                      <option value="sellable">{t("till.returns.sellable")}</option>
                      <option value="waste">{t("till.returns.waste")}</option>
                    </select>
                  </td>
                  {noReceipt && (
                    <td>
                      <button type="button" className="btn till-btn" disabled={locked} aria-label={t("till.returns.remove", { name: r.name })}
                        onClick={() => setRows((list) => list.filter((x) => x.id !== r.id))}>×</button>
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {firstProblem && <p role="alert" className="form-error">{firstProblem}</p>}

        {(showTable || noReceipt) && (
          <>
            {noReceipt && methods.length <= 1 ? (
              <p className="returns-cash-only">{t("till.returns.cashOnly")}</p>
            ) : (
              <Field label={t("till.returns.method")}>
                {(p) => (
                  <select {...p} disabled={locked} value={methodCode} onChange={(e) => chooseMethod(e.target.value)}>
                    {methods.map((c) => <option key={c} value={c}>{tenderLabel(c)}</option>)}
                  </select>
                )}
              </Field>
            )}
            {sharedMax !== null && (
              <div className="returns-limits">
                <ul aria-label={t("till.returns.limits")}>
                  {openCredit.map((m) => (
                    <li key={m.method}>{t("till.returns.limit", { method: tenderLabel(m.method), amount: money(m.remaining_minor) })}</li>
                  ))}
                  <li>{t("till.returns.limit", { method: sharedLabel, amount: money(sharedMax) })}</li>
                </ul>
                {closed.map((c) => <p key={c}>{t("till.returns.closed", { method: tenderLabel(c) })}</p>)}
                <p>{t("till.returns.overLimit")}</p>
              </div>
            )}
            {needsReference && methodCode !== "" && (
              <Field label={t("till.pay.reference")} hint={methodConf?.requires_reference ? t("till.pay.referenceRequired") : t("till.pay.referenceOptional")}>
                {(p) => <input {...p} maxLength={REFERENCE_MAX} autoComplete="off" spellCheck={false} dir="ltr" disabled={locked} value={reference} onChange={(e) => setReference(e.target.value)} />}
              </Field>
            )}
            {needsCard && (
              <Field label={t("till.giftCard.code")}>
                {(p) => <input {...p} dir="ltr" autoComplete="off" spellCheck={false} disabled={locked} value={cardCode} onChange={(e) => setCardCode(e.target.value)} />}
              </Field>
            )}
            {refIsCard && <p role="alert" className="form-error">{t("till.pay.cardNumber")}</p>}
            <Field label={noReceipt ? t("till.sell.reason") : t("till.returns.reasonOptional")}>
              {(p) => <input {...p} maxLength={REASON_MAX} autoComplete="off" dir="auto" disabled={locked} value={reason} onChange={(e) => setReason(e.target.value)} />}
            </Field>
          </>
        )}

        {error && <p role="alert" className="form-error">{error}</p>}
        {phase === "unknown" && <p role="status">{t("till.returns.closeLocked")}</p>}
        <div className="toolbar">
          {phase === "unknown" ? (
            <button type="button" className="btn btn--primary till-btn" onClick={() => void submit()}>{t("till.pay.retry")}</button>
          ) : (
            <button type="button" className="btn btn--primary till-btn" disabled={!canSubmit} onClick={() => void submit()}>{t("till.returns.refund")}</button>
          )}
          <button type="button" className="btn till-btn" disabled={phase === "sending" || phase === "unknown"} onClick={onClose}>{t("till.pay.close")}</button>
        </div>
      </div>
    </Dialog>
  );
}
