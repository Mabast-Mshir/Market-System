import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { ApiError } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { formatMajor } from "../../lib/format";
import { LineSummary } from "./BasketView";
import type { BasketLine } from "./useBasket";
import { WeightDialog } from "./WeightDialog";
import { parseCount } from "./weight";

/**
 * Raises the quantity of a line (F3). Taking items off is a void, so a smaller number is not
 * sent: the cashier is told to void the line and scan again (and so is a void_required answer).
 */
export function QuantityDialog({ line, onSubmit, onClose }: {
  line: BasketLine;
  onSubmit: (quantity: number) => Promise<unknown>;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const [text, setText] = useState(String(line.quantity));
  const [fieldError, setFieldError] = useState<string | null>(null);
  const [serverError, setServerError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  if (line.unit_type === "weight") {
    return (
      <WeightDialog
        title={t("till.sell.quantity.title")} summary={<LineSummary line={line} />} submitLabel={t("till.sell.quantity.submit")}
        initial={formatMajor(line.quantity, 3).replace(/\.?0+$/, "")} minGrams={line.quantity}
        onSubmit={async (grams) => { await onSubmit(grams); onClose(); }} onClose={onClose}
      />
    );
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    setServerError(null);
    setFieldError(null);
    const trimmed = text.trim();
    if (/^[0-9]+$/.test(trimmed) && Number(trimmed) < line.quantity) {
      setServerError(t("errors.void_required"));
      return;
    }
    const quantity = parseCount(trimmed);
    if (quantity === null) {
      setFieldError(t("errors.quantity_invalid"));
      return;
    }
    if (quantity === line.quantity) return onClose();
    setPending(true);
    try {
      await onSubmit(quantity);
      onClose();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return;
      setServerError(apiErrorText(err)); // void_required has its own translated guidance
    } finally {
      setPending(false);
    }
  }

  return (
    <Dialog title={t("till.sell.quantity.title")} onClose={onClose}>
      <form onSubmit={submit} className="till-dialog">
        <LineSummary line={line} />
        <Field label={t("till.sell.quantity.label")} error={fieldError ?? undefined}>
          {(p) => (
            <input {...p} data-autofocus inputMode="numeric" autoComplete="off" dir="ltr" value={text}
              onChange={(e) => setText(e.target.value)} />
          )}
        </Field>
        {serverError && <p role="alert" className="form-error">{serverError}</p>}
        <div className="toolbar">
          <button type="submit" className="btn btn--primary till-btn" disabled={pending}>{t("till.sell.quantity.submit")}</button>
          <button type="button" className="btn till-btn" onClick={onClose}>{t("till.sell.cancel")}</button>
        </div>
      </form>
    </Dialog>
  );
}
