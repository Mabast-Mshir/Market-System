import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch } from "../../api/client";
import type { components } from "../../api/schema";
import { useAuth } from "../../app/auth";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { amountExample, formatMoney, parseMoney } from "../../lib/format";
import { looksLikeCardNumber } from "../till/payRules";

type OpenShift = components["schemas"]["OpenShiftOut"];
type ShiftOut = components["schemas"]["ShiftOut"];

const openShiftsKey = ["shifts", "open"] as const;
const REASON_MAX = 200;

/**
 * A supervisor's back-office list of open shifts, with a force close for one the cashier left
 * open (ruling F-3). The count is blind: nothing on this page shows the expected cash until the
 * shift is closed. The server refuses while the till has a sale in progress.
 */
export function OpenShiftsPage() {
  const { t, i18n } = useTranslation();
  const { me } = useAuth();
  const store = me!.store;
  const shifts = useQuery({ queryKey: openShiftsKey, queryFn: () => apiFetch<OpenShift[]>("/api/shifts/open") });
  const [closing, setClosing] = useState<OpenShift | null>(null);
  const [result, setResult] = useState<{ shift: OpenShift; out: ShiftOut } | null>(null);
  const money = (minor: number | null | undefined) =>
    formatMoney(minor ?? 0, store.currency_exponent, store.currency_code, i18n.language);
  const when = (iso: string) =>
    new Intl.DateTimeFormat(i18n.language, { timeZone: store.timezone, dateStyle: "short", timeStyle: "short" }).format(new Date(iso));

  return (
    <section aria-labelledby="open-shifts-title">
      <h1 id="open-shifts-title">{t("shifts.title")}</h1>
      <p>{t("shifts.intro")}</p>
      {result && (
        <div role="status" className="panel">
          <p>{t("shifts.closed", { till: result.shift.till_code, cashier: result.shift.cashier })}</p>
          <dl className="shift-figures">
            <div><dt>{t("shifts.expected")}</dt><dd><bdi dir="ltr">{money(result.out.expected_minor)}</bdi></dd></div>
            <div><dt>{t("shifts.counted")}</dt><dd><bdi dir="ltr">{money(result.out.counted_minor)}</bdi></dd></div>
            <div><dt>{t("shifts.variance")}</dt><dd><bdi dir="ltr">{money(result.out.variance_minor)}</bdi></dd></div>
          </dl>
        </div>
      )}
      {shifts.isError && <p role="alert" className="form-error">{apiErrorText(shifts.error)}</p>}
      {shifts.data && shifts.data.length === 0 && <p>{t("shifts.none")}</p>}
      {shifts.data && shifts.data.length > 0 && (
        <table className="table">
          <thead>
            <tr>
              <th scope="col">{t("shifts.till")}</th>
              <th scope="col">{t("shifts.cashier")}</th>
              <th scope="col">{t("shifts.opened")}</th>
              <th scope="col"><span className="sr-only">{t("shifts.actions")}</span></th>
            </tr>
          </thead>
          <tbody>
            {shifts.data.map((s) => (
              <tr key={s.id}>
                <td><span dir="ltr">{s.till_code}</span></td>
                <td><span dir="auto">{s.cashier}</span></td>
                <td><bdi dir="ltr">{when(s.opened_at)}</bdi></td>
                <td>
                  <button type="button" className="btn" aria-label={t("shifts.forceCloseNamed", { till: s.till_code, cashier: s.cashier })}
                    onClick={() => { setResult(null); setClosing(s); }}>
                    {t("shifts.forceClose")}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {closing && (
        <ForceCloseDialog shift={closing} exponent={store.currency_exponent} onClose={() => setClosing(null)}
          onDone={(out) => { setResult({ shift: closing, out }); setClosing(null); }} />
      )}
    </section>
  );
}

function ForceCloseDialog({ shift, exponent, onClose, onDone }: {
  shift: OpenShift; exponent: number; onClose: () => void; onDone: (out: ShiftOut) => void;
}) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [amount, setAmount] = useState("");
  const [reason, setReason] = useState("");
  const minor = parseMoney(amount, exponent);
  const text = reason.trim();
  const card = looksLikeCardNumber(reason);
  const valid = minor !== null && minor >= 0 && text !== "" && text.length <= REASON_MAX && !card;
  const mutation = useMutation({
    mutationFn: (body: { counted_minor: number; reason: string }) =>
      apiFetch<ShiftOut>(`/api/shifts/${shift.id}/force-close`, { method: "POST", json: body }),
    onSuccess: (out) => {
      void qc.invalidateQueries({ queryKey: openShiftsKey });
      onDone(out);
    },
  });

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!valid || minor === null || mutation.isPending) return;
    mutation.mutate({ counted_minor: minor, reason: text });
  }

  return (
    <Dialog title={t("shifts.dialogTitle")} onClose={onClose}>
      <form onSubmit={submit} className="panel">
        <p>{t("shifts.dialogBody", { till: shift.till_code, cashier: shift.cashier })}</p>
        <Field label={t("shifts.countedCash")} hint={amountExample(exponent)}>
          {(p) => <input {...p} data-autofocus inputMode="decimal" autoComplete="off" dir="ltr" value={amount} onChange={(e) => setAmount(e.target.value)} />}
        </Field>
        <Field label={t("shifts.reason")}>
          {(p) => <input {...p} maxLength={REASON_MAX} autoComplete="off" dir="auto" value={reason} onChange={(e) => setReason(e.target.value)} />}
        </Field>
        {card && <p role="alert" className="form-error">{t("errors.card_number")}</p>}
        {mutation.isError && <p role="alert" className="form-error">{apiErrorText(mutation.error)}</p>}
        <div className="toolbar">
          <button type="submit" className="btn btn--primary" disabled={!valid || mutation.isPending}>{t("shifts.forceClose")}</button>
          <button type="button" className="btn" onClick={onClose}>{t("shifts.cancel")}</button>
        </div>
      </form>
    </Dialog>
  );
}
