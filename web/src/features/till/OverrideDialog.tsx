import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { ApiError, ApprovalCancelled } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { amountExample, parseMoney } from "../../lib/format";
import { LineSummary } from "./BasketView";
import type { BasketLine } from "./useBasket";
import { useTillSession } from "./useTillSession";

/** A new unit price for one line (F6), with a reason; a supervisor approves if the server says so. */
export function OverrideDialog({ line, onSubmit, onClose }: {
  line: BasketLine;
  onSubmit: (unitPriceMinor: number, reason: string) => Promise<unknown>;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const { device, can } = useTillSession();
  const exponent = device.store.currency_exponent;
  const [price, setPrice] = useState("");
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const minor = parseMoney(price, exponent);
  const valid = minor !== null && reason.trim() !== "";

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!valid) return;
    setError(null);
    setPending(true);
    try {
      await onSubmit(minor, reason.trim());
      onClose();
    } catch (err) {
      if (err instanceof ApprovalCancelled || (err instanceof ApiError && err.status === 401)) return;
      setError(apiErrorText(err));
    } finally {
      setPending(false);
    }
  }

  return (
    <Dialog title={t("till.sell.override.title")} onClose={onClose}>
      <form onSubmit={submit} className="till-dialog">
        <LineSummary line={line} />
        <Field label={t("till.sell.override.price")} hint={amountExample(exponent)}>
          {(p) => (
            <input {...p} data-autofocus inputMode="decimal" autoComplete="off" dir="ltr" value={price}
              onChange={(e) => setPrice(e.target.value)} />
          )}
        </Field>
        <Field label={t("till.sell.reason")}>
          {(p) => <input {...p} maxLength={200} autoComplete="off" value={reason} onChange={(e) => setReason(e.target.value)} />}
        </Field>
        {!can("till.price_override") && <p className="field__hint">{t("till.sell.needsApproval")}</p>}
        {error && <p role="alert" className="form-error">{error}</p>}
        <div className="toolbar">
          <button type="submit" className="btn btn--primary till-btn" disabled={!valid || pending}>{t("till.sell.override.submit")}</button>
          <button type="button" className="btn till-btn" onClick={onClose}>{t("till.sell.cancel")}</button>
        </div>
      </form>
    </Dialog>
  );
}
