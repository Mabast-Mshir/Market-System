import { useMutation } from "@tanstack/react-query";
import { useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import type { components } from "../../api/schema";
import { ApiError, ApprovalCancelled, apiFetch, withApproval } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { alreadyRecorded } from "../../lib/alreadyRecorded";
import { apiErrorText } from "../../lib/errors";
import { useShiftId } from "./api";
import { noSaleKeys } from "./drawerKeys";
import { printDoc } from "./printDoc";
import { useTillSession } from "./useTillSession";
import { isUnknownOutcome } from "../../lib/outcome";
import { useFormKeys } from "../../lib/requestKeys";

const REASON_MAX = 200;

/**
 * Opens the drawer without a sale: a reason, a supervisor if the server asks, then the slip
 * prints. The request carries an idempotency key (drawerKeys.ts): if the answer is lost the form
 * locks and offers only Retry, so one no-sale is never logged twice.
 */
export function NoSaleDialog({ onClose }: { onClose: () => void }) {
  const { t } = useTranslation();
  const keys = useFormKeys(noSaleKeys);
  const shiftId = useShiftId();
  const { user } = useTillSession();
  const sent = useRef(""); // the signature of the request a Retry repeats
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [phase, setPhase] = useState<"edit" | "sending" | "unknown" | "replayed">("edit");
  const locked = phase !== "edit";
  const canClose = phase === "edit" || phase === "replayed";
  const mutation = useMutation({
    gcTime: 0,
    mutationFn: (v: { reason: string; idempotency_key: string }) =>
      withApproval(
        (approval) => apiFetch<components["schemas"]["NoSaleSlip"]>("/api/till/no-sale", { method: "POST", json: { ...v, approval } }),
        "till.no_sale",
      ),
  });
  const text = reason.trim();

  async function send() {
    if (text === "") return;
    if (phase !== "unknown") sent.current = JSON.stringify([shiftId, text]);
    const sig = sent.current;
    const key = keys.send(sig);
    setError(null);
    setPhase("sending");
    try {
      const slip = await mutation.mutateAsync({ reason: text, idempotency_key: key });
      keys.recorded(sig);
      if (slip.replayed_at) {
        setNote(alreadyRecorded(slip.replayed_at, user?.store.timezone ?? "UTC"));
        setPhase("replayed"); // not closed as if it had just been recorded
      } else onClose();
      printDoc(slip); // the slip is what opens the drawer
    } catch (err) {
      if (isUnknownOutcome(err)) {
        keys.unanswered(sig); // kept even across a sign-out
        setPhase("unknown");
        setError(t("till.noSale.unknown"));
        return;
      }
      keys.refused(sig); // keeps the key if an earlier attempt went unanswered
      setPhase("edit");
      if (err instanceof ApprovalCancelled || (err instanceof ApiError && err.status === 401)) return;
      setError(apiErrorText(err));
    }
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    if (phase === "edit") void send();
  }

  return (
    <Dialog title={t("till.noSale.title")} onClose={() => (canClose ? onClose() : undefined)}>
      <form onSubmit={submit} className="till-dialog">
        <p>{t("till.noSale.body")}</p>
        <Field label={t("till.sell.reason")}>
          {(p) => <input {...p} data-autofocus maxLength={REASON_MAX} autoComplete="off" dir="auto" disabled={locked} value={reason} onChange={(e) => setReason(e.target.value)} />}
        </Field>
        {error && <p role="alert" className="form-error">{error}</p>}
        {note && <p role="status" className="form-note">{note}</p>}
        <div className="toolbar">
          {phase === "unknown" ? (
            <button type="button" className="btn btn--primary till-btn" onClick={() => void send()}>{t("till.pay.retry")}</button>
          ) : phase !== "replayed" && (
            <button type="submit" className="btn btn--primary till-btn" disabled={text === "" || phase === "sending"}>{t("till.noSale.submit")}</button>
          )}
          <button type="button" className="btn till-btn" disabled={!canClose} onClick={onClose}>{t(phase === "replayed" ? "till.pay.done" : "till.sell.cancel")}</button>
        </div>
      </form>
    </Dialog>
  );
}
