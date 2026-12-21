import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { ApiError, ApprovalCancelled, apiFetch, withApproval, type ApprovalIn } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { amountExample, parseMoney } from "../../lib/format";
import { shiftKey } from "./api";
import { useTillSession } from "./useTillSession";

const KINDS = ["paid_in", "paid_out", "pickup"] as const;
type Kind = (typeof KINDS)[number];
const PERMISSION = "till.cash_movement";

/** Paid in, paid out or pickup, each with an amount and a reason; asks a supervisor if the server says so. */
export function CashMovementDialog({ onClose }: { onClose: () => void }) {
  const { t } = useTranslation();
  const { device, can } = useTillSession();
  const exponent = device.store.currency_exponent;
  const queryClient = useQueryClient();
  const [kind, setKind] = useState<Kind>("paid_in");
  const [amount, setAmount] = useState("");
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  const minor = parseMoney(amount, exponent);
  const valid = minor !== null && minor > 0 && reason.trim() !== "";
  const mutation = useMutation({
    gcTime: 0,
    mutationFn: (v: { kind: Kind; amount_minor: number; reason: string }) =>
      withApproval(
        (approval: ApprovalIn | undefined) =>
          apiFetch<unknown>("/api/shifts/current/cash-movements", { method: "POST", json: { ...v, approval } }),
        PERMISSION,
      ),
  });

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!valid) return;
    setError(null);
    try {
      await mutation.mutateAsync({ kind, amount_minor: minor, reason: reason.trim() });
      void queryClient.invalidateQueries({ queryKey: shiftKey });
      onClose();
    } catch (err) {
      if (err instanceof ApprovalCancelled) return; // the cashier changed their mind: stay here
      if (err instanceof ApiError && err.status === 401) return; // the lock screen takes over
      setError(apiErrorText(err));
    }
  }

  return (
    <Dialog title={t("till.cash.title")} onClose={onClose}>
      <form onSubmit={submit} className="till-dialog">
        <fieldset className="till-kinds">
          <legend>{t("till.cash.kind")}</legend>
          {KINDS.map((k) => (
            <label key={k} className="check">
              <input type="radio" name="kind" checked={kind === k} onChange={() => setKind(k)} />
              {t(`till.cash.${k}`)}
            </label>
          ))}
        </fieldset>
        <Field label={t("till.cash.amount")} hint={amountExample(exponent)}>
          {(p) => (
            <input {...p} data-autofocus inputMode="decimal" autoComplete="off" dir="ltr" value={amount}
              onChange={(e) => setAmount(e.target.value)} />
          )}
        </Field>
        <Field label={t("till.cash.reason")}>
          {(p) => <input {...p} maxLength={200} autoComplete="off" value={reason} onChange={(e) => setReason(e.target.value)} />}
        </Field>
        {!can(PERMISSION) && <p className="field__hint">{t("till.cash.needsApproval")}</p>}
        {error && <p role="alert" className="form-error">{error}</p>}
        <div className="toolbar">
          <button type="submit" className="btn btn--primary till-btn" disabled={!valid || mutation.isPending}>
            {mutation.isPending ? t("till.cash.submitting") : t("till.cash.submit")}
          </button>
          <button type="button" className="btn till-btn" onClick={onClose}>{t("till.cash.cancel")}</button>
        </div>
      </form>
    </Dialog>
  );
}
