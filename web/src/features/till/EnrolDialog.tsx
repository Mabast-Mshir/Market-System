import { useMutation } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { ApiError, apiFetch } from "../../api/client";
import type { components } from "../../api/schema";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import type { TillCustomer } from "./CustomerDialog";
import { isUnknownOutcome } from "../../lib/outcome";

type Enrol = components["schemas"]["EnrolBody"];

/** Signs up a new member at the till. */
export function EnrolDialog({ onEnrolled, onClose }: {
  onEnrolled: (customer: TillCustomer) => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [email, setEmail] = useState("");
  const [card, setCard] = useState("");
  const [receipts, setReceipts] = useState(false);
  const [marketing, setMarketing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const enrol = useMutation({
    gcTime: 0,
    mutationFn: (body: Enrol) => apiFetch<TillCustomer>("/api/till/customers", { method: "POST", json: body }),
  });
  const ready = name.trim() !== "" && [phone, email, card].some((v) => v.trim() !== "");

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!ready || enrol.isPending) return;
    setError(null);
    try {
      const created = await enrol.mutateAsync({
        name: name.trim(),
        phone: phone.trim() || null,
        email: email.trim() || null,
        card_code: card.trim() || null,
        email_receipts: receipts,
        marketing_consent: marketing,
      });
      onEnrolled(created);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return;
      setError(isUnknownOutcome(err) ? t("till.customer.enrol.unknown") : apiErrorText(err));
    }
  }

  return (
    <Dialog title={t("till.customer.enrol.title")} onClose={onClose}>
      <form onSubmit={submit} className="till-dialog pay-form" noValidate>
        <Field label={t("till.customer.enrol.name")}>
          {(p) => <input {...p} data-autofocus dir="auto" maxLength={80} autoComplete="off" value={name} onChange={(e) => setName(e.target.value)} />}
        </Field>
        <Field label={t("till.customer.phone")} hint={t("till.customer.enrol.contactHint")}>
          {(p) => <input {...p} dir="ltr" inputMode="tel" maxLength={20} autoComplete="off" value={phone} onChange={(e) => setPhone(e.target.value)} />}
        </Field>
        <Field label={t("till.customer.enrol.email")}>
          {(p) => <input {...p} dir="ltr" type="email" autoComplete="off" value={email} onChange={(e) => setEmail(e.target.value)} />}
        </Field>
        <Field label={t("till.customer.card")}>
          {(p) => <input {...p} dir="ltr" maxLength={20} autoComplete="off" spellCheck={false} value={card} onChange={(e) => setCard(e.target.value)} />}
        </Field>
        <label className="check">
          <input type="checkbox" checked={receipts} onChange={(e) => setReceipts(e.target.checked)} />
          {t("till.customer.enrol.emailReceipts")}
        </label>
        <label className="check">
          <input type="checkbox" checked={marketing} onChange={(e) => setMarketing(e.target.checked)} />
          {t("till.customer.enrol.marketing")}
        </label>
        {error && <p role="alert" className="form-error">{error}</p>}
        <div className="toolbar">
          <button type="submit" className="btn btn--primary till-btn" disabled={!ready || enrol.isPending}>{t("till.customer.enrol.submit")}</button>
          <button type="button" className="btn till-btn" onClick={onClose}>{t("till.sell.cancel")}</button>
        </div>
      </form>
    </Dialog>
  );
}
