import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { ApiError } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { parseMoney } from "../../lib/format";
import { isExpired, type Card } from "../stored-value/api";
import { CardSummary } from "../stored-value/CardSummary";
import { useTillSettings } from "./api";
import { useCardLookup } from "./useCardLookup";
import { useTillMoney, useTillSession } from "./useTillSession";

/** Puts money on a gift card: scan it, see what it holds, choose the amount. The server settles. */
export function CardLoadDialog({ onLoad, onClose }: {
  onLoad: (code: string, amountMinor: number) => Promise<unknown>;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const money = useTillMoney();
  const exponent = useTillSession().device.store.currency_exponent;
  const settings = useTillSettings(true);
  const card = useCardLookup();
  const [amount, setAmount] = useState("");
  const [busy, setBusy] = useState(false);

  /** Why this card cannot be loaded, as far as the till can tell, or null. */
  function refusal(c: Card): string | null {
    if (c.kind !== "gift_card") return t("errors.not_a_gift_card");
    if (c.status === "blocked") return t("errors.stored_value_blocked");
    if (c.status === "active" && isExpired(c)) return t("errors.stored_value_expired");
    if (c.status === "active" && settings.data?.gift_card_reload === false) return t("errors.reload_disabled");
    return null;
  }

  const found = card.found && settings.data && !refusal(card.found.card) ? card.found : null;
  const refused = card.found && settings.data ? refusal(card.found.card) : null;
  const min = settings.data?.gift_card_min_load_minor ?? 0;
  const max = found && settings.data ? settings.data.gift_card_max_balance_minor - found.card.balance_minor : 0;
  const full = found !== null && max < min;
  const range = t("till.giftCard.range", { min: money(min), max: money(Math.max(0, max)) });
  const minor = parseMoney(amount, exponent);
  const outOfRange = amount.trim() !== "" && (minor === null || minor < min || minor > max || minor <= 0);
  const ready = found !== null && !full && !busy && minor !== null && minor > 0 && !outOfRange;

  async function check(e: FormEvent) {
    e.preventDefault();
    setAmount("");
    await card.find();
  }

  async function add(e: FormEvent) {
    e.preventDefault();
    if (!ready || !found || minor === null) return;
    setBusy(true);
    card.setError(null);
    try {
      await onLoad(found.code, minor);
      card.clear();
      onClose();
    } catch (err) {
      setBusy(false);
      if (!(err instanceof ApiError && err.status === 401)) card.setError(apiErrorText(err));
    }
  }

  return (
    <Dialog title={t("till.giftCard.title")} onClose={() => (busy ? undefined : onClose())}>
      <div className="till-dialog">
        <form onSubmit={check} className="pay-form">
          <Field label={t("till.giftCard.code")}>
            {(p) => <input {...p} data-autofocus dir="ltr" autoComplete="off" spellCheck={false} disabled={busy} value={card.text} onChange={(e) => card.setText(e.target.value)} />}
          </Field>
          <div className="toolbar">
            <button type="submit" className="btn till-btn" disabled={busy || card.pending || card.text.trim() === ""}>{t("storedValue.check")}</button>
          </div>
        </form>
        {settings.isError && <p role="alert" className="form-error">{apiErrorText(settings.error)}</p>}
        {card.found && <CardSummary card={card.found.card} money={money} />}
        {refused && <p role="alert" className="form-error">{refused}</p>}
        {full && <p role="alert" className="form-error">{t("till.giftCard.full")}</p>}
        {found && !full && (
          <form onSubmit={add} className="pay-form">
            <Field label={t("till.giftCard.amount")} hint={range}>
              {(p) => <input {...p} autoFocus inputMode="decimal" dir="ltr" autoComplete="off" disabled={busy} value={amount} onChange={(e) => setAmount(e.target.value)} />}
            </Field>
            {outOfRange && <p role="alert" className="form-error">{range}</p>}
            <div className="toolbar">
              <button type="submit" className="btn btn--primary till-btn" disabled={!ready}>{t("till.giftCard.add")}</button>
            </div>
          </form>
        )}
        {card.error && <p role="alert" className="form-error">{card.error}</p>}
        <div className="toolbar">
          <button type="button" className="btn till-btn" disabled={busy} onClick={onClose}>{t("till.sell.close")}</button>
        </div>
      </div>
    </Dialog>
  );
}
