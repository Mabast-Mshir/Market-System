import { useMutation } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { ApiError, ApprovalCancelled, apiFetch, withApproval } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import type { ReceiptDoc } from "./checkoutApi";
import { printDoc } from "./printDoc";

const REASON_MAX = 200;

/** Opens the drawer without a sale: a reason, a supervisor if the server asks, then the slip prints. */
export function NoSaleDialog({ onClose }: { onClose: () => void }) {
  const { t } = useTranslation();
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  const mutation = useMutation({
    gcTime: 0,
    mutationFn: (text: string) =>
      withApproval(
        (approval) => apiFetch<ReceiptDoc>("/api/till/no-sale", { method: "POST", json: { reason: text, approval } }),
        "till.no_sale",
      ),
  });
  const text = reason.trim();

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (text === "" || mutation.isPending) return;
    setError(null);
    try {
      const slip = await mutation.mutateAsync(text);
      onClose();
      printDoc(slip); // the slip is what opens the drawer
    } catch (err) {
      if (err instanceof ApprovalCancelled || (err instanceof ApiError && err.status === 401)) return;
      setError(apiErrorText(err));
    }
  }

  return (
    <Dialog title={t("till.noSale.title")} onClose={onClose}>
      <form onSubmit={submit} className="till-dialog">
        <p>{t("till.noSale.body")}</p>
        <Field label={t("till.sell.reason")}>
          {(p) => <input {...p} data-autofocus maxLength={REASON_MAX} autoComplete="off" dir="auto" value={reason} onChange={(e) => setReason(e.target.value)} />}
        </Field>
        {error && <p role="alert" className="form-error">{error}</p>}
        <div className="toolbar">
          <button type="submit" className="btn btn--primary till-btn" disabled={text === "" || mutation.isPending}>{t("till.noSale.submit")}</button>
          <button type="button" className="btn till-btn" onClick={onClose}>{t("till.sell.cancel")}</button>
        </div>
      </form>
    </Dialog>
  );
}
