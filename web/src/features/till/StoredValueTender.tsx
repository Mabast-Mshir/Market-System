import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Field } from "../../components/Field";
import { formatMajor, parseMoney } from "../../lib/format";
import { isExpired, type Card } from "../stored-value/api";
import { CardSummary } from "../stored-value/CardSummary";
import { useCardLookup } from "./useCardLookup";
import { useTillMoney, useTillSession } from "./useTillSession";

export type StoredKind = "gift_card" | "store_credit";
/** A card payment to add: the code is sent with the sale, only `masked` is ever shown. */
export type StoredPayment = { amount: number; cardId: string; code: string; masked: string };

/**
 * Pays with a gift card or a store credit note: scan it, see its balance, add the amount. `cap`
 * is the most that may still be paid this way (what is left to pay, and only for goods).
 */
export function StoredValueTender({ kind, cap, usedCardIds, disabled, onAdd }: {
  kind: StoredKind;
  cap: number;
  usedCardIds: string[];
  disabled: boolean;
  onAdd: (payment: StoredPayment) => void;
}) {
  const { t } = useTranslation();
  const money = useTillMoney();
  const exponent = useTillSession().device.store.currency_exponent;
  const card = useCardLookup();
  const [amount, setAmount] = useState("");
  const holdsOnly = (minor: number) => t("till.pay.cardBalance", { amount: money(minor) });

  /** Why this card cannot pay, as far as the till can tell, or null. The server decides. */
  function refusal(c: Card): string | null {
    if (c.kind !== kind) return t(kind === "gift_card" ? "errors.not_a_gift_card" : "errors.not_store_credit");
    if (c.status === "blocked") return t("errors.stored_value_blocked");
    if (c.status !== "active") return t("errors.stored_value_inactive");
    if (isExpired(c)) return t("errors.stored_value_expired");
    if (usedCardIds.includes(c.id)) return t("errors.tender_duplicate_card");
    if (c.balance_minor <= 0) return holdsOnly(c.balance_minor);
    if (cap <= 0) return t("till.pay.cardCap", { amount: money(0) });
    return null;
  }

  const refused = card.found ? refusal(card.found.card) : null;
  const found = card.found && !refused ? card.found : null;
  const minor = parseMoney(amount, exponent);
  let problem: string | null = null;
  if (found && minor !== null) {
    if (minor > found.card.balance_minor) problem = holdsOnly(found.card.balance_minor);
    else if (minor > cap) problem = t("till.pay.cardCap", { amount: money(cap) });
  }
  const ready = found !== null && minor !== null && minor > 0 && problem === null && !disabled;

  async function check(e: FormEvent) {
    e.preventDefault();
    setAmount("");
    const c = await card.find();
    const fill = c ? Math.min(c.balance_minor, cap) : 0;
    if (fill > 0) setAmount(formatMajor(fill, exponent));
  }

  function add(e: FormEvent) {
    e.preventDefault();
    if (!ready || !found || minor === null) return;
    onAdd({ amount: minor, cardId: found.card.id, code: found.code, masked: found.card.code_masked });
    card.clear();
  }

  return (
    <div className="pay-form">
      <form onSubmit={check} className="pay-form">
        <Field label={t("till.pay.cardCode")}>
          {(p) => <input {...p} data-autofocus autoFocus dir="ltr" autoComplete="off" spellCheck={false} disabled={disabled} value={card.text} onChange={(e) => card.setText(e.target.value)} />}
        </Field>
        <div className="toolbar">
          <button type="submit" className="btn till-btn" disabled={disabled || card.pending || card.text.trim() === ""}>{t("storedValue.check")}</button>
        </div>
      </form>
      {card.error && <p role="alert" className="form-error">{card.error}</p>}
      {card.found && <CardSummary card={card.found.card} money={money} />}
      {refused && <p role="alert" className="form-error">{refused}</p>}
      {found && (
        <form onSubmit={add} className="pay-form">
          <Field label={t("till.pay.amount")}>
            {(p) => <input {...p} autoFocus inputMode="decimal" dir="ltr" autoComplete="off" disabled={disabled} value={amount} onChange={(e) => setAmount(e.target.value)} />}
          </Field>
          {problem && <p role="alert" className="form-error">{problem}</p>}
          <div className="toolbar">
            <button type="submit" className="btn btn--primary till-btn" disabled={!ready}>{t("till.pay.add")}</button>
          </div>
        </form>
      )}
    </div>
  );
}
