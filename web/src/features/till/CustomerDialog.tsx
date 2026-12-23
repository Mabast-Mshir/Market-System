import { useMutation } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { ApiError, apiFetch } from "../../api/client";
import type { components } from "../../api/schema";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { maskCode } from "../../lib/mask";
import { EnrolDialog } from "./EnrolDialog";
import { useTillSession } from "./useTillSession";

export type TillCustomer = components["schemas"]["CustomerShortOut"];
type Lookup = components["schemas"]["LookupBody"];

/**
 * Finds a member by card code or phone number and attaches them to the basket. What is typed is
 * sent in a POST body, cleared at once and kept nowhere (the lookup is not cached).
 */
export function CustomerDialog({ onAttach, onClose }: {
  onAttach: (customerId: string) => Promise<unknown>;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const { can } = useTillSession();
  const [card, setCard] = useState("");
  const [phone, setPhone] = useState("");
  const [matches, setMatches] = useState<TillCustomer[] | null>(null);
  const [enrolling, setEnrolling] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const lookup = useMutation({
    gcTime: 0,
    mutationFn: (body: Lookup) => apiFetch<TillCustomer[]>("/api/till/customers/lookup", { method: "POST", json: body }),
  });
  const [attaching, setAttaching] = useState(false);

  const fail = (e: unknown) => {
    if (!(e instanceof ApiError && e.status === 401)) setError(apiErrorText(e));
  };

  async function find(e: FormEvent) {
    e.preventDefault();
    const cardCode = card.trim();
    const digits = phone.replace(/[\s()+-]/g, "");
    if ((cardCode === "" && digits === "") || lookup.isPending) return;
    setCard("");
    setPhone("");
    setError(null);
    setMatches(null);
    try {
      setMatches(await lookup.mutateAsync({ ...(cardCode ? { card_code: cardCode } : {}), ...(digits ? { phone: digits } : {}) }));
    } catch (err) {
      fail(err);
    } finally {
      lookup.reset(); // drop the typed code from the mutation's state
    }
  }

  async function attach(customerId: string) {
    setError(null);
    setAttaching(true);
    try {
      await onAttach(customerId);
      onClose();
    } catch (err) {
      setAttaching(false);
      fail(err);
    }
  }

  return (
    <Dialog title={t("till.customer.title")} onClose={onClose}>
      <div className="till-dialog">
        <form onSubmit={find} className="pay-form">
          <Field label={t("till.customer.card")}>
            {(p) => <input {...p} data-autofocus dir="ltr" autoComplete="off" spellCheck={false} value={card} onChange={(e) => setCard(e.target.value)} />}
          </Field>
          <Field label={t("till.customer.phone")}>
            {(p) => <input {...p} dir="ltr" inputMode="tel" autoComplete="off" value={phone} onChange={(e) => setPhone(e.target.value)} />}
          </Field>
          <div className="toolbar">
            <button type="submit" className="btn btn--primary till-btn" disabled={lookup.isPending || (card.trim() === "" && phone.trim() === "")}>
              {t("till.customer.find")}
            </button>
          </div>
        </form>
        {matches?.length === 0 && <p role="status">{t("till.customer.none")}</p>}
        {matches && matches.length > 0 && (
          <ul className="sell-results">
            {matches.map((m) => (
              <li key={m.id}>
                <button type="button" className="btn till-btn sell-results__item" disabled={attaching} onClick={() => void attach(m.id)}>
                  <span dir="auto">{m.name}</span>
                  {m.phone_last4 && <bdi dir="ltr" className="sell-results__meta">{maskCode(m.phone_last4)}</bdi>}
                </button>
              </li>
            ))}
          </ul>
        )}
        {error && <p role="alert" className="form-error">{error}</p>}
        <div className="toolbar">
          {can("customers.enrol") && (
            <button type="button" className="btn till-btn" onClick={() => setEnrolling(true)}>{t("till.customer.enrol.title")}</button>
          )}
          <button type="button" className="btn till-btn" onClick={onClose}>{t("till.sell.close")}</button>
        </div>
      </div>
      {enrolling && (
        <EnrolDialog
          onEnrolled={(c) => {
            setEnrolling(false);
            setMatches([c]); // still here to pick if attaching fails
            void attach(c.id);
          }}
          onClose={() => setEnrolling(false)}
        />
      )}
    </Dialog>
  );
}
