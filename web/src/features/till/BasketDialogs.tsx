import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { ApiError, ApprovalCancelled } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { LineSummary } from "./BasketView";
import type { BasketLine } from "./useBasket";
import { useTillSession } from "./useTillSession";

/** Asks "are you sure?" before suspending (F7). */
export function SuspendDialog({ onConfirm, onClose }: { onConfirm: () => Promise<unknown>; onClose: () => void }) {
  const { t } = useTranslation();
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  async function confirm() {
    setError(null);
    setPending(true);
    try {
      await onConfirm();
      onClose();
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 401)) setError(apiErrorText(err));
    } finally {
      setPending(false);
    }
  }
  return (
    <Dialog title={t("till.sell.suspend.title")} onClose={onClose}>
      <div className="till-dialog">
        <p>{t("till.sell.suspend.body")}</p>
        {error && <p role="alert" className="form-error">{error}</p>}
        <div className="toolbar">
          <button type="button" data-autofocus className="btn btn--primary till-btn" disabled={pending} onClick={() => void confirm()}>
            {t("till.sell.suspend.submit")}
          </button>
          <button type="button" className="btn till-btn" onClick={onClose}>{t("till.sell.cancel")}</button>
        </div>
      </div>
    </Dialog>
  );
}

/** Voids the whole basket: needs a reason, and a supervisor if the server says so. */
export function VoidBasketDialog({ onSubmit, onClose }: { onSubmit: (reason: string) => Promise<unknown>; onClose: () => void }) {
  const { t } = useTranslation();
  const { can } = useTillSession();
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (reason.trim() === "") return;
    setError(null);
    setPending(true);
    try {
      await onSubmit(reason.trim());
      onClose();
    } catch (err) {
      if (err instanceof ApprovalCancelled || (err instanceof ApiError && err.status === 401)) return;
      setError(apiErrorText(err));
    } finally {
      setPending(false);
    }
  }
  return (
    <Dialog title={t("till.sell.voidBasket.title")} onClose={onClose}>
      <form onSubmit={submit} className="till-dialog">
        <p>{t("till.sell.voidBasket.body")}</p>
        <Field label={t("till.sell.reason")}>
          {(p) => <input {...p} data-autofocus maxLength={200} autoComplete="off" value={reason} onChange={(e) => setReason(e.target.value)} />}
        </Field>
        {!can("till.void_basket") && <p className="field__hint">{t("till.sell.needsApproval")}</p>}
        {error && <p role="alert" className="form-error">{error}</p>}
        <div className="toolbar">
          <button type="submit" className="btn till-btn" disabled={reason.trim() === "" || pending}>{t("till.sell.voidBasket.submit")}</button>
          <button type="button" className="btn till-btn" onClick={onClose}>{t("till.sell.cancel")}</button>
        </div>
      </form>
    </Dialog>
  );
}

/** Confirms voiding one line (F4): shows which, takes an optional reason, Enter confirms. */
export function VoidLineDialog({ line, onSubmit, onClose }: { line: BasketLine; onSubmit: (reason: string) => Promise<unknown>; onClose: () => void }) {
  const { t } = useTranslation();
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (pending) return;
    setError(null);
    setPending(true);
    try {
      await onSubmit(reason.trim());
      onClose();
    } catch (err) {
      if (err instanceof ApprovalCancelled || (err instanceof ApiError && err.status === 401)) return;
      setError(apiErrorText(err));
    } finally {
      setPending(false);
    }
  }
  return (
    <Dialog title={t("till.sell.voidLine.title")} onClose={onClose}>
      <form onSubmit={submit} className="till-dialog">
        <LineSummary line={line} />
        <Field label={t("till.sell.voidLine.reason")}>
          {(p) => (
            <input {...p} data-autofocus maxLength={200} autoComplete="off" list="till-void-reasons" value={reason}
              onChange={(e) => setReason(e.target.value)} />
          )}
        </Field>
        <datalist id="till-void-reasons">
          {(["mistake", "customerChanged", "damaged"] as const).map((k) => <option key={k} value={t(`till.sell.voidLine.reasons.${k}`)} />)}
        </datalist>
        {error && <p role="alert" className="form-error">{error}</p>}
        <div className="toolbar">
          <button type="submit" className="btn btn--primary till-btn" disabled={pending}>{t("till.sell.voidLine.submit")}</button>
          <button type="button" className="btn till-btn" onClick={onClose}>{t("till.sell.cancel")}</button>
        </div>
      </form>
    </Dialog>
  );
}
