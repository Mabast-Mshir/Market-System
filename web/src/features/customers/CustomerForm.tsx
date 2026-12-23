import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import type { components } from "../../api/schema";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";

export type Customer = components["schemas"]["CustomerOut"];
export type CustomerPatch = Partial<components["schemas"]["CustomerPatch"]>;

/** Edits a member. Only what changed is sent. The card code arrives masked, so it is never
 *  put in a field: a new one is typed, or the card is removed. */
export function CustomerForm({ customer, onSave, onClose }: {
  customer: Customer;
  onSave: (patch: CustomerPatch) => Promise<unknown>;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const [name, setName] = useState(customer.name ?? "");
  const [phone, setPhone] = useState(customer.phone ?? "");
  const [email, setEmail] = useState(customer.email ?? "");
  const [card, setCard] = useState("");
  const [removeCard, setRemoveCard] = useState(false);
  const [receipts, setReceipts] = useState(customer.email_receipts);
  const [marketing, setMarketing] = useState(customer.marketing_consent);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (saving) return;
    const patch: CustomerPatch = {};
    for (const [key, value] of [["name", name], ["phone", phone], ["email", email]] as const) {
      if (value.trim() !== (customer[key] ?? "")) patch[key] = value.trim() || null;
    }
    if (removeCard) patch.card_code = null;
    else if (card.trim() !== "") patch.card_code = card.trim();
    if (receipts !== customer.email_receipts) patch.email_receipts = receipts;
    if (marketing !== customer.marketing_consent) patch.marketing_consent = marketing;
    if (Object.keys(patch).length === 0) return onClose();
    setError(null);
    setSaving(true);
    try {
      await onSave(patch);
      onClose();
    } catch (err) {
      setSaving(false);
      setError(apiErrorText(err));
    }
  }

  return (
    <form onSubmit={submit} className="panel" noValidate aria-label={t("customers.edit")}>
      <Field label={t("customers.name")}>
        {(p) => <input {...p} dir="auto" maxLength={80} autoComplete="off" value={name} onChange={(e) => setName(e.target.value)} />}
      </Field>
      <Field label={t("customers.phone")}>
        {(p) => <input {...p} dir="ltr" inputMode="tel" maxLength={20} autoComplete="off" value={phone} onChange={(e) => setPhone(e.target.value)} />}
      </Field>
      <Field label={t("customers.email")}>
        {(p) => <input {...p} dir="ltr" type="email" autoComplete="off" value={email} onChange={(e) => setEmail(e.target.value)} />}
      </Field>
      <Field label={t("customers.newCard")} hint={t("customers.newCardHint")}>
        {(p) => <input {...p} dir="ltr" maxLength={20} autoComplete="off" spellCheck={false} disabled={removeCard} value={card} onChange={(e) => setCard(e.target.value)} />}
      </Field>
      {customer.card_code && (
        <label className="check">
          <input type="checkbox" checked={removeCard} onChange={(e) => setRemoveCard(e.target.checked)} />
          {t("customers.removeCard")}
        </label>
      )}
      <label className="check">
        <input type="checkbox" checked={receipts} onChange={(e) => setReceipts(e.target.checked)} />
        {t("customers.emailReceipts")}
      </label>
      <label className="check">
        <input type="checkbox" checked={marketing} onChange={(e) => setMarketing(e.target.checked)} />
        {t("customers.marketing")}
      </label>
      {error && <p role="alert" className="form-error">{error}</p>}
      <div className="toolbar">
        <button type="submit" className="btn btn--primary" disabled={saving}>{t("customers.save")}</button>
        <button type="button" className="btn" onClick={onClose}>{t("customers.cancel")}</button>
      </div>
    </form>
  );
}
