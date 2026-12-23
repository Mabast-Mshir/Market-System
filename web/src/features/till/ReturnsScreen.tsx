import { useMutation, useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { ApiError, ApprovalCancelled, apiFetch, withApproval } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { formatQuantity } from "../../lib/format";
import { useDebounced } from "../../lib/useDebounced";
import { displayName, type Product, type ProductPage } from "../products/types";
import { useTillSettings } from "./api";
import { createReturn, fetchReturnable, findSaleByReceipt, printReturnReceipt, type ReturnBody, type ReturnOut, type SaleOut } from "./checkoutApi";
import { looksLikeCardNumber } from "./payRules";
import { printDoc } from "./printDoc";
import { clearReturnKey, markReturnUnknown, returnKey } from "./returnKey";
import { isUnknownOutcome } from "./useScanQueue";
import { useTillMoney } from "./useTillSession";
import { parseKgUnbounded } from "./weight";

type Disposition = "sellable" | "waste";
type Unit = "each" | "weight";
/** One line to return: a sale line (with a receipt) or a product (without). `remaining` is the server's. */
type Row = { id: string; saleLineId?: string; productId?: string; name: string; unit: Unit; sold?: number; remaining: number | null; qty: string; disposition: Disposition };
type Phase = "edit" | "sending" | "unknown" | "done";

const REASON_MAX = 200;
const REFERENCE_MAX = 40;

/** What the cashier typed as a quantity: "" is none; whole items, or kg (3 decimals) for weighed lines. null is invalid. */
export function parseReturnQty(text: string, unit: Unit): number | null {
  const s = text.trim();
  if (s === "") return 0;
  if (unit === "each") return /^[0-9]{1,5}$/.test(s) ? Number(s) : null;
  return parseKgUnbounded(s);
}

/** Takes goods back: by receipt (with an original-tender option) or, cash only, without one. */
export function ReturnsScreen({ onClose }: { onClose: () => void }) {
  const { t, i18n } = useTranslation();
  const money = useTillMoney();
  const settings = useTillSettings(true);
  const tenders = settings.data?.tenders ?? [];
  const cashTender = tenders.find((x) => x.kind === "cash");

  const [noReceipt, setNoReceipt] = useState(false);
  const [code, setCode] = useState("");
  const [sale, setSale] = useState<SaleOut | null>(null);
  const [rows, setRows] = useState<Row[]>([]);
  const [method, setMethod] = useState("");
  const [reference, setReference] = useState("");
  // The gift card a refund goes back to: a secret, so it is cleared once the server answers.
  const [cardCode, setCardCode] = useState("");
  const [reason, setReason] = useState("");
  const [phase, setPhase] = useState<Phase>("edit");
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ReturnOut | null>(null);
  const [printNote, setPrintNote] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const term = useDebounced(search.trim(), 250);

  const lookup = useMutation({
    gcTime: 0,
    mutationFn: async (receipt: string) => {
      const found = await findSaleByReceipt(receipt);
      return { found, lines: await fetchReturnable(found.id) };
    },
  });
  const submitReturn = useMutation({
    gcTime: 0,
    mutationFn: (v: { key: string; core: Omit<ReturnBody, "idempotency_key" | "approval">; permission: string }) =>
      withApproval((approval) => createReturn({ idempotency_key: v.key, ...v.core, approval }), v.permission),
  });
  const products = useQuery({
    queryKey: ["till", "products", term],
    enabled: noReceipt && term !== "",
    queryFn: () => apiFetch<ProductPage>(`/api/products?${new URLSearchParams({ search: term, limit: "20", status: "active" })}`),
  });

  const locked = phase !== "edit";
  const fmtQty = (n: number, unit: Unit) => (unit === "weight" ? formatQuantity(n / 1000, "weight", i18n.language) : formatQuantity(n, "each", i18n.language));
  const tenderLabel = (c: string) => {
    const x = tenders.find((v) => v.code === c);
    return x ? x.label[i18n.language] ?? x.label.en ?? Object.values(x.label)[0] ?? c : c;
  };

  // Methods: cash always; with a receipt also each non-cash tender the sale was paid with. A new
  // store credit note depends on the store's setting instead, not on how the sale was paid.
  const creditRule = settings.data?.store_credit_refunds;
  const creditAllowed = creditRule === "always" || ((noReceipt || !sale) && creditRule === "no_receipt");
  const creditTender = creditAllowed ? tenders.find((x) => x.kind === "store_credit") : undefined;
  const used = noReceipt || !sale ? [] : [...new Set(sale.payments.filter((p) => !p.is_cash).map((p) => p.method))];
  const methods = [
    ...(cashTender ? [cashTender.code] : []),
    ...used.filter((c) => tenders.some((x) => x.code === c && x.kind !== "store_credit")),
    ...(creditTender ? [creditTender.code] : []),
  ];
  const methodCode = methods.includes(method) ? method : methods[0] ?? "";
  const methodConf = tenders.find((x) => x.code === methodCode);
  const methodIsCash = methodConf?.kind === "cash";
  const needsCard = methodConf?.kind === "gift_card";
  // Cash, points and card refunds have no reference of the cashier's (the server writes its own).
  const needsReference = !methodIsCash && !["points", "gift_card", "store_credit"].includes(methodConf?.kind ?? "");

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
    setSale(null);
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
      const { found, lines } = await lookup.mutateAsync(receipt);
      setSale(found);
      setMethod("");
      setReference("");
      setCardCode("");
      setRows(
        lines.map((l) => ({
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
      setSale(null);
      setRows([]);
      setError(apiErrorText(err));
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

  async function submit() {
    if (!canSubmit && phase !== "unknown") return;
    const core: Omit<ReturnBody, "idempotency_key" | "approval"> = {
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
    const sig = JSON.stringify(core);
    const key = returnKey(sig); // same request, same key, even after a close and reopen
    setError(null);
    setPhase("sending");
    try {
      const ret = await submitReturn.mutateAsync({ key, core, permission: noReceipt ? "refunds.no_receipt" : "refunds.issue" });
      clearReturnKey();
      submitReturn.reset(); // drop the card code from the mutation's state
      setCardCode("");
      setResult(ret);
      setPhase("done");
      await printSlip(ret.id);
    } catch (err) {
      if (err instanceof ApprovalCancelled || (err instanceof ApiError && err.status === 401)) {
        setPhase("edit");
        return;
      }
      if (isUnknownOutcome(err)) {
        markReturnUnknown(); // kept even across a sign-out
        setPhase("unknown");
        setError(t("till.returns.unknown"));
        return;
      }
      // Refused, so nothing was paid: forget the key and the card code in its slot. A key whose
      // earlier attempt went unanswered is kept, as that one may still have been paid.
      clearReturnKey({ keepUnknown: true });
      submitReturn.reset();
      setCardCode("");
      setPhase("edit");
      setError(apiErrorText(err));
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
          <p role="status">{t("till.returns.done")}</p>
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
