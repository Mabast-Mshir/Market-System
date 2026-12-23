import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { ApiError, ApprovalCancelled } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { formatMajor, parseMoney } from "../../lib/format";
import { useTillSettings } from "./api";
import { completeSale, printSaleReceipt, type SaleOut } from "./checkoutApi";
import { dropPaymentKey, paymentKey } from "./paymentKey";
import { cashDue, looksLikeCardNumber, maxPointsSpend, pointsFor, quickAmounts } from "./payRules";
import { printDoc } from "./printDoc";
import { isUnknownOutcome } from "./useScanQueue";
import { basketKey, type BasketOut } from "./useBasket";
import { useTillMoney, useTillSession } from "./useTillSession";

/** Pauses before each retry of a payment whose outcome is unknown: 0.5, 1, 2 and 4 s. */
export const PAY_BACKOFF_MS = [500, 1000, 2000, 4000] as const;
const MAX_TENDERS = 10;
const REFERENCE_MAX = 40;

type Entry = { id: number; code: string; cash: boolean; points: boolean; label: string; amount: number; reference: string };
type Phase = "edit" | "sending" | "checking" | "manual" | "done";

const sleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms));
/** Why the entries cannot be sent, or null. Mirrors the server's tender rules so the cashier is told early. */
function problem(entries: Entry[], total: number, increment: number): "count" | "tooMuch" | "overpaid" | null {
  if (entries.length > MAX_TENDERS) return "count";
  const sum = entries.reduce((s, e) => s + e.amount, 0);
  if (!Number.isSafeInteger(sum)) return "tooMuch";
  const nonCash = entries.filter((e) => !e.cash).reduce((s, e) => s + e.amount, 0);
  if (nonCash > total) return "tooMuch";
  if (entries.some((e) => e.cash) && cashDue(total - nonCash, increment) === 0) return "overpaid";
  return null;
}

/** The payment screen: tenders in, what is left, then complete the sale and show the change. */
export function PayScreen({ basket, onPaid, onClose }: {
  basket: BasketOut;
  onPaid: (sale: SaleOut) => void;
  onClose: () => void;
}) {
  const { t, i18n } = useTranslation();
  const money = useTillMoney();
  const { device } = useTillSession();
  const exponent = device.store.currency_exponent;
  const settings = useTillSettings(true);
  const queryClient = useQueryClient();
  // The total this screen shows and sends; a total_changed refusal replaces it with the server's.
  const [total, setTotal] = useState(basket.totals.total_minor);

  const [entries, setEntries] = useState<Entry[]>([]);
  const [code, setCode] = useState<string | null>(null);
  const [amount, setAmount] = useState("");
  const [reference, setReference] = useState("");
  const [phase, setPhase] = useState<Phase>("edit");
  const [error, setError] = useState<string | null>(null);
  const [sale, setSale] = useState<SaleOut | null>(null);
  const [printNote, setPrintNote] = useState<string | null>(null);
  // The member's points balance; null without a member or while loyalty is off.
  const [balance, setBalance] = useState<number | null>(basket.customer?.points_balance ?? null);
  const seq = useRef(0);
  const alive = useRef(true);
  const completeRef = useRef<HTMLButtonElement>(null);
  useEffect(() => () => void (alive.current = false), []);

  const pay = useMutation({
    gcTime: 0,
    mutationFn: completeSale,
    // The basket is gone as soon as the sale is stored, even if this screen was closed meanwhile.
    onSuccess: () => queryClient.setQueryData(basketKey, null),
  });

  const rates = settings.data?.loyalty_enabled && balance !== null ? settings.data : null;
  const tenders = (settings.data?.tenders ?? []).filter((x) => x.kind !== "points" || rates !== null);
  const increment = settings.data?.cash_rounding_minor ?? 1;
  const chosen = tenders.find((x) => x.code === code) ?? null;
  const isCash = chosen?.kind === "cash";
  const isPoints = chosen?.kind === "points";
  const label = (x: { code: string; label: Record<string, string> }) => x.label[i18n.language] ?? x.label.en ?? Object.values(x.label)[0] ?? x.code;

  const nonCash = entries.filter((e) => !e.cash).reduce((s, e) => s + e.amount, 0);
  const cashIn = entries.filter((e) => e.cash).reduce((s, e) => s + e.amount, 0);
  const hasCash = entries.some((e) => e.cash);
  const due = Math.max(0, total - nonCash);
  const cashLeft = cashDue(due, increment);
  const remaining = hasCash ? Math.max(0, cashLeft - cashIn) : due;
  const entryProblem = problem(entries, total, increment);
  const settled = entries.length > 0 && entryProblem === null && (hasCash ? cashIn >= cashLeft : nonCash === total);

  // What a cash tender would be: exact is what is still due, rounded to the cash increment.
  const exact = cashDue(Math.max(0, hasCash ? cashLeft - cashIn : due), increment);
  const quick = isCash ? quickAmounts(exact, settings.data?.denominations ?? [], increment) : [];

  // What points may still pay: not the gift card loads, and not what points already pay here.
  const pointsIn = entries.filter((e) => e.points).reduce((s, e) => s + e.amount, 0);
  const spent = rates && pointsIn > 0 ? pointsFor(pointsIn, rates.redeem_points, rates.redeem_value_minor) ?? 0 : 0;
  const goodsLeft = total - (basket.totals.total_minor - basket.totals.goods_total_minor) - pointsIn;
  const owing = hasCash ? Math.max(0, total - nonCash - cashIn) : due;
  const pointsMax = rates && balance !== null
    ? maxPointsSpend(balance - spent, rates.redeem_points, rates.redeem_value_minor, Math.min(owing, goodsLeft))
    : 0;

  const parsed = parseMoney(amount, exponent);
  const refText = reference.trim();
  const needsReference = !isCash && !isPoints;
  const refIsCard = needsReference && looksLikeCardNumber(reference);
  const refBad = needsReference && (refText.length > REFERENCE_MAX || /[\u0000-\u001f\u007f]/.test(reference));
  const refMissing = needsReference && chosen?.requires_reference === true && refText === "";
  const next: Entry | null =
    chosen && parsed !== null && parsed > 0
      ? { id: -1, code: chosen.code, cash: isCash, points: isPoints, label: label(chosen), amount: parsed, reference: needsReference ? refText : "" }
      : null;
  const nextProblem = next ? problem([...entries, next], total, increment) : null;

  // The server's points rules, told early: whole points, the balance, the minimum per sale.
  let pointsProblem: string | null = null;
  if (next?.points && rates && balance !== null) {
    const cost = pointsFor(next.amount, rates.redeem_points, rates.redeem_value_minor);
    if (cost === null) pointsProblem = t("errors.points_amount_invalid");
    else if (spent + cost > balance) pointsProblem = t("errors.points_insufficient");
    else if (spent + cost < rates.min_redeem_points) pointsProblem = t("till.pay.belowMinimum", { n: rates.min_redeem_points });
  }
  const canAdd = next !== null && !refIsCard && !refBad && !refMissing && nextProblem === null && pointsProblem === null && phase === "edit";

  useEffect(() => {
    if (settled && phase === "edit") completeRef.current?.focus();
  }, [settled, phase]);

  function choose(codeOf: string) {
    setCode(codeOf);
    setReference("");
    const kind = tenders.find((x) => x.code === codeOf)?.kind;
    const fill = kind === "cash" ? exact : kind === "points" ? pointsMax : owing;
    setAmount(fill > 0 ? formatMajor(fill, exponent) : "");
  }

  function add(e: FormEvent) {
    e.preventDefault();
    if (!canAdd || !next) return;
    setEntries((list) => [...list, { ...next, id: ++seq.current }]);
    setCode(null);
    setAmount("");
    setReference("");
    setError(null);
  }

  async function printReceipt(saleId: string) {
    try {
      printDoc(await printSaleReceipt(saleId));
    } catch (e) {
      if (e instanceof ApprovalCancelled) return;
      if (alive.current) setPrintNote(`${t("till.pay.printFailed")} ${e instanceof ApiError ? apiErrorText(e) : ""}`.trim());
    }
  }

  async function complete() {
    if (phase !== "edit" && phase !== "manual") return; // already running: the status line says so
    if (!settled) {
      setError(t("till.pay.cannotComplete")); // never a silent no-op
      return;
    }
    setError(null);
    setPhase("sending");
    // One key for this basket, kept outside this screen: a retry (here or after closing it) reuses it.
    const body = {
      basket_id: basket.id,
      idempotency_key: paymentKey(basket.id),
      expected_total_minor: total, // the total this screen shows
      tenders: entries.map((e) => ({ method: e.code, amount_minor: e.amount, ...(e.cash || e.reference === "" ? {} : { reference: e.reference }) })),
    };
    for (let attempt = 0; ; attempt++) {
      try {
        const done = await pay.mutateAsync(body);
        dropPaymentKey(basket.id);
        onPaid(done);
        if (alive.current) {
          setSale(done);
          setPhase("done");
        }
        void printReceipt(done.id);
        return;
      } catch (e) {
        if (!alive.current) return;
        if (e instanceof ApiError && e.status === 401) {
          setPhase("edit"); // the till locks; the same key is used when the cashier tries again
          return;
        }
        if (!isUnknownOutcome(e)) {
          if (e instanceof ApiError && (e.code === "basket_changed" || e.code === "basket_empty" || e.code === "total_changed")) {
            void queryClient.invalidateQueries({ queryKey: basketKey });
          }
          const changedTo = e instanceof ApiError && e.code === "total_changed"
            ? (e.details as { total_minor?: number } | null)?.total_minor
            : undefined;
          if (changedTo !== undefined) {
            // Nothing was written, so the payment key stays. The payments were for the old total.
            setTotal(changedTo);
            setEntries([]);
            setCode(null);
            setAmount("");
            setReference("");
            setError(t("till.pay.totalChanged", { amount: money(changedTo) }));
          } else {
            if (e instanceof ApiError && ["points_insufficient", "customer_required", "loyalty_disabled"].includes(e.code)) {
              // The points payments no longer stand: show what the server has now.
              const now = e.code === "points_insufficient" ? (e.details as { balance?: number } | null)?.balance : undefined;
              setBalance(now ?? null);
              setEntries((list) => list.filter((x) => !x.points));
              setCode(null);
              void queryClient.invalidateQueries({ queryKey: basketKey });
            }
            setError(apiErrorText(e));
          }
          setPhase("edit");
          return;
        }
        if (attempt >= PAY_BACKOFF_MS.length) {
          setPhase("manual");
          return;
        }
        setPhase("checking");
        await sleep(PAY_BACKOFF_MS[attempt]);
        if (!alive.current) return;
      }
    }
  }

  const busy = phase === "sending" || phase === "checking";
  const close = () => {
    if (!busy) onClose();
  };

  if (phase === "done" && sale) {
    return (
      <Dialog title={t("till.pay.title")} onClose={close}>
        <div className="till-dialog till-dialog--wide pay">
          <p role="status">{t("till.pay.saleDone")}</p>
          <div className="pay-figure">
            <span className="pay-figure__label">{t("till.pay.change")}</span>
            <strong data-testid="pay-change" className="pay-figure--large" dir="ltr">{money(sale.change_minor)}</strong>
          </div>
          {printNote && <p role="alert" className="form-error">{printNote}</p>}
          <div className="toolbar">
            <button type="button" data-autofocus className="btn btn--primary till-btn" onClick={onClose}>{t("till.pay.done")}</button>
          </div>
        </div>
      </Dialog>
    );
  }

  const hint = nextProblem ?? entryProblem;
  return (
    <Dialog title={t("till.pay.title")} onClose={close}>
      <div className="till-dialog till-dialog--wide pay">
        {settings.isPending && <p role="status">{t("till.loading")}</p>}
        {settings.isError && <p role="alert" className="form-error">{apiErrorText(settings.error)}</p>}
        <div className="pay-figures">
          <div className="pay-figure">
            <span className="pay-figure__label">{t("till.pay.total")}</span>
            <strong className="pay-figure--big" data-testid="pay-total" dir="ltr">{money(total)}</strong>
          </div>
          <div className="pay-figure">
            <span className="pay-figure__label">{t("till.pay.remaining")}</span>
            <strong className="pay-figure--big" data-testid="pay-remaining" dir="ltr">{money(remaining)}</strong>
          </div>
        </div>

        <div className="pay-tenders" role="group" aria-label={t("till.pay.method")}>
          {tenders.map((x) => (
            <button key={x.code} type="button" className={`btn till-btn${x.code === code ? " btn--primary" : ""}`} aria-pressed={x.code === code}
              disabled={phase !== "edit" || entries.length >= MAX_TENDERS} onClick={() => choose(x.code)}>
              {label(x)}
            </button>
          ))}
        </div>

        {chosen && (
          <form onSubmit={add} className="pay-form">
            <Field label={t("till.pay.amount")}>
              {(p) => (
                <input {...p} data-autofocus inputMode="decimal" autoComplete="off" dir="ltr" value={amount} onChange={(e) => setAmount(e.target.value)} />
              )}
            </Field>
            {quick.length > 0 && (
              <div className="pay-quick" role="group" aria-label={t("till.pay.quick")}>
                {quick.map((q, i) => (
                  <button key={q} type="button" className="btn till-btn" onClick={() => setAmount(formatMajor(q, exponent))}>
                    {i === 0 ? `${t("till.pay.exact")} ` : ""}<bdi dir="ltr">{money(q)}</bdi>
                  </button>
                ))}
              </div>
            )}
            {isPoints && balance !== null && (
              <p className="field__hint">{t("till.pay.pointsAvailable", { count: balance, amount: money(pointsMax) })}</p>
            )}
            {pointsProblem && <p role="alert" className="form-error">{pointsProblem}</p>}
            {needsReference && (
              <Field label={t("till.pay.reference")} hint={chosen.requires_reference ? t("till.pay.referenceRequired") : t("till.pay.referenceOptional")}>
                {(p) => (
                  <input {...p} maxLength={REFERENCE_MAX} autoComplete="off" spellCheck={false} dir="ltr" value={reference} onChange={(e) => setReference(e.target.value)} />
                )}
              </Field>
            )}
            {refIsCard && <p role="alert" className="form-error">{t("till.pay.cardNumber")}</p>}
            {hint && <p className="field__hint">{t(`till.pay.problem.${hint}`)}</p>}
            <div className="toolbar">
              <button type="submit" className="btn btn--primary till-btn" disabled={!canAdd}>{t("till.pay.add")}</button>
            </div>
          </form>
        )}

        {entries.length > 0 && (
          <ul className="pay-list" aria-label={t("till.pay.payments")}>
            {entries.map((e) => (
              <li key={e.id}>
                <span>{e.label}</span>
                <bdi dir="ltr">{money(e.amount)}</bdi>
                {e.reference && <bdi dir="ltr" className="pay-list__ref">{e.reference}</bdi>}
                <button type="button" className="btn till-btn" disabled={phase !== "edit"} aria-label={t("till.pay.remove", { label: e.label })}
                  onClick={() => setEntries((list) => list.filter((x) => x.id !== e.id))}>×</button>
              </li>
            ))}
          </ul>
        )}

        {phase === "checking" && <p role="status" className="pay-checking">{t("till.pay.checking")}</p>}
        {phase === "sending" && <p role="status">{t("till.pay.sending")}</p>}
        {phase === "manual" && <p role="alert" className="form-error">{t("till.pay.noAnswer")}</p>}
        {error && <p role="alert" className="form-error">{error}</p>}

        <div className="toolbar">
          {phase === "manual" ? (
            <button type="button" className="btn btn--primary till-btn" onClick={() => void complete()}>{t("till.pay.retry")}</button>
          ) : (
            <button ref={completeRef} type="button" className="btn btn--primary till-btn" disabled={!settled || busy} onClick={() => void complete()}>
              {t("till.pay.completeSale")}
            </button>
          )}
          <button type="button" className="btn till-btn" disabled={busy} onClick={close}>{t("till.pay.close")}</button>
        </div>
      </div>
    </Dialog>
  );
}
