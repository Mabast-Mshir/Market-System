import { useState, type FormEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { ApiError, ApprovalCancelled } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { parseKgToGrams, parseKgUnbounded } from "./weight";

/** The weight in kg (up to 3 decimals), sent as integer grams from 1 g to 100 kg. */
export function WeightDialog({ title, summary, code, initial = "", minGrams, submitLabel, onSubmit, onClose }: {
  title?: string;
  /** What is being weighed or changed (shown above the field). */
  summary?: ReactNode;
  /** The scanned code that led here. */
  code?: string;
  initial?: string;
  /** Raising only: a smaller weight shows the void guidance instead of being sent. */
  minGrams?: number;
  submitLabel?: string;
  onSubmit: (grams: number) => Promise<unknown>;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const [text, setText] = useState(initial);
  const [fieldError, setFieldError] = useState<string | null>(null);
  const [serverError, setServerError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setServerError(null);
    const raw = parseKgUnbounded(text);
    if (raw !== null && minGrams !== undefined && raw < minGrams) {
      setFieldError(null);
      setServerError(t("errors.void_required"));
      return;
    }
    const grams = parseKgToGrams(text);
    if (grams === null) {
      setFieldError(t("till.sell.weight.invalid"));
      return;
    }
    setFieldError(null);
    if (minGrams !== undefined && grams === minGrams) return onClose();
    setPending(true);
    try {
      await onSubmit(grams);
    } catch (err) {
      if (err instanceof ApprovalCancelled || (err instanceof ApiError && err.status === 401)) return;
      setServerError(apiErrorText(err));
    } finally {
      setPending(false);
    }
  }

  return (
    <Dialog title={title ?? t("till.sell.weight.title")} onClose={onClose}>
      <form onSubmit={submit} className="till-dialog">
        {code && <p>{t("till.sell.weight.scanned")} <strong dir="ltr">{code}</strong></p>}
        {summary}
        <Field label={t("till.sell.weight.label")} hint={t("till.sell.weight.hint")} error={fieldError ?? undefined}>
          {(p) => (
            <input {...p} data-autofocus inputMode="decimal" autoComplete="off" dir="ltr" value={text}
              onChange={(e) => setText(e.target.value)} />
          )}
        </Field>
        {serverError && <p role="alert" className="form-error">{serverError}</p>}
        <div className="toolbar">
          <button type="submit" className="btn btn--primary till-btn" disabled={pending}>{submitLabel ?? t("till.sell.weight.submit")}</button>
          <button type="button" className="btn till-btn" onClick={onClose}>{t("till.sell.cancel")}</button>
        </div>
      </form>
    </Dialog>
  );
}
