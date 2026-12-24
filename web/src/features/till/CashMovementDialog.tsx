import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import type { components } from "../../api/schema";
import { ApiError, ApprovalCancelled, apiFetch, withApproval, type ApprovalIn } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { alreadyRecorded } from "../../lib/alreadyRecorded";
import { apiErrorText } from "../../lib/errors";
import { amountExample, parseMoney } from "../../lib/format";
import { shiftKey, useShiftId } from "./api";
import { cashMovementKeys } from "./drawerKeys";
import { isUnknownOutcome } from "../../lib/outcome";
import { useFormKeys } from "../../lib/requestKeys";
import { useTillSession } from "./useTillSession";

const KINDS = ["paid_in", "paid_out", "pickup"] as const;
type Kind = (typeof KINDS)[number];
const PERMISSION = "till.cash_movement";
type Movement = { kind: Kind; amount_minor: number; reason: string };

/**
 * Paid in, paid out or pickup, each with an amount and a reason; asks a supervisor if the server
 * says so. One idempotency key per movement (drawerKeys.ts): when the server's answer is lost the
 * form locks and offers only Retry, which sends the same body with the same key.
 */
export function CashMovementDialog({ onClose }: { onClose: () => void }) {
  const { t } = useTranslation();
  const keys = useFormKeys(cashMovementKeys);
  const shiftId = useShiftId();
  const sent = useRef(""); // the signature of the request a Retry repeats
  const { device, can, user } = useTillSession();
  const exponent = device.store.currency_exponent;
  const queryClient = useQueryClient();
  const [kind, setKind] = useState<Kind>("paid_in");
  const [amount, setAmount] = useState("");
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [phase, setPhase] = useState<"edit" | "sending" | "unknown" | "replayed">("edit");
  const minor = parseMoney(amount, exponent);
  const valid = minor !== null && minor > 0 && reason.trim() !== "";
  const locked = phase !== "edit";
  const canClose = phase === "edit" || phase === "replayed";
  const mutation = useMutation({
    gcTime: 0,
    mutationFn: (v: Movement & { idempotency_key: string }) =>
      withApproval(
        (approval: ApprovalIn | undefined) =>
          apiFetch<components["schemas"]["CashMovementOut"]>("/api/shifts/current/cash-movements", { method: "POST", json: { ...v, approval } }),
        PERMISSION,
      ),
  });

  async function send() {
    if (!valid || minor === null) return;
    const movement: Movement = { kind, amount_minor: minor, reason: reason.trim() };
    if (phase !== "unknown") sent.current = JSON.stringify([shiftId, movement]);
    const sig = sent.current;
    const key = keys.send(sig); // same movement in this shift, same key
    setError(null);
    setPhase("sending");
    try {
      const movementMade = await mutation.mutateAsync({ ...movement, idempotency_key: key });
      keys.recorded(sig);
      void queryClient.invalidateQueries({ queryKey: shiftKey });
      if (movementMade.replayed_at) {
        setNote(alreadyRecorded(movementMade.replayed_at, user?.store.timezone ?? "UTC"));
        setPhase("replayed"); // not closed as if it had just been recorded
      } else onClose();
    } catch (err) {
      if (isUnknownOutcome(err)) {
        keys.unanswered(sig); // kept even across a sign-out
        setPhase("unknown"); // it may be recorded: only the same request may go again
        setError(t("till.cash.unknown"));
        return;
      }
      keys.refused(sig); // keeps the key if an earlier attempt went unanswered
      setPhase("edit");
      if (err instanceof ApprovalCancelled) return; // the cashier changed their mind: stay here
      if (err instanceof ApiError && err.status === 401) return; // the lock screen takes over
      setError(apiErrorText(err));
    }
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    if (phase === "edit") void send();
  }

  return (
    <Dialog title={t("till.cash.title")} onClose={() => (canClose ? onClose() : undefined)}>
      <form onSubmit={submit} className="till-dialog">
        <fieldset className="till-kinds" disabled={locked}>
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
            <input {...p} data-autofocus inputMode="decimal" autoComplete="off" dir="ltr" disabled={locked} value={amount}
              onChange={(e) => setAmount(e.target.value)} />
          )}
        </Field>
        <Field label={t("till.cash.reason")}>
          {(p) => <input {...p} maxLength={200} autoComplete="off" dir="auto" disabled={locked} value={reason} onChange={(e) => setReason(e.target.value)} />}
        </Field>
        {!can(PERMISSION) && <p className="field__hint">{t("till.cash.needsApproval")}</p>}
        {error && <p role="alert" className="form-error">{error}</p>}
        {note && <p role="status" className="form-note">{note}</p>}
        <div className="toolbar">
          {phase === "unknown" ? (
            <button type="button" className="btn btn--primary till-btn" onClick={() => void send()}>{t("till.pay.retry")}</button>
          ) : phase !== "replayed" && (
            <button type="submit" className="btn btn--primary till-btn" disabled={!valid || phase === "sending"}>
              {phase === "sending" ? t("till.cash.submitting") : t("till.cash.submit")}
            </button>
          )}
          <button type="button" className="btn till-btn" disabled={!canClose} onClick={onClose}>{t(phase === "replayed" ? "till.pay.done" : "till.cash.cancel")}</button>
        </div>
      </form>
    </Dialog>
  );
}
