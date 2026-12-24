import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch } from "../../api/client";
import type { components } from "../../api/schema";
import { useAuth } from "../../app/auth";
import { Field } from "../../components/Field";
import { alreadyRecorded } from "../../lib/alreadyRecorded";
import { apiErrorText } from "../../lib/errors";
import { formatDateTime, formatMoney, parseMoney } from "../../lib/format";
import { isUnknownOutcome } from "../../lib/outcome";
import { useFormKeys } from "../../lib/requestKeys";
import { lookupCard, type Card } from "./api";
import { cardAdjustKeys } from "./cardAdjustKey";
import { CardSummary } from "./CardSummary";

type Entries = components["schemas"]["EntryPageOut"];

const REASON_MAX = 200;

const entriesKey = (id: string) => ["stored-value", id, "entries"];

/** Block or unblock, with the reason the audit log keeps. */
function BlockForm({ card, onChange }: { card: Card; onChange: (card: Card) => void }) {
  const { t } = useTranslation();
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  const action = card.status === "blocked" ? "unblock" : "block";
  const send = useMutation({
    gcTime: 0,
    mutationFn: (text: string) => apiFetch<Card>(`/api/gift-cards/${card.id}/${action}`, { method: "POST", json: { reason: text } }),
  });
  const ready = reason.trim() !== "" && !send.isPending;

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!ready) return;
    setError(null);
    try {
      onChange(await send.mutateAsync(reason.trim()));
      setReason("");
    } catch (err) {
      setError(apiErrorText(err));
    }
  }

  return (
    <form onSubmit={submit} className="panel" aria-label={t(`storedValue.${action}`)}>
      <Field label={t("storedValue.reason")}>
        {(p) => <input {...p} dir="auto" maxLength={REASON_MAX} autoComplete="off" value={reason} onChange={(e) => setReason(e.target.value)} />}
      </Field>
      {error && <p role="alert" className="form-error">{error}</p>}
      <button type="submit" className="btn" disabled={!ready}>{t(`storedValue.${action}`)}</button>
    </form>
  );
}

/** A manual correction of the balance. Money-moving: one key per adjustment until it is answered. */
function AdjustForm({ card, onAdjusted, onUnsure }: { card: Card; onAdjusted: (balance: number) => void; onUnsure: () => void }) {
  const { t } = useTranslation();
  const store = useAuth().me!.store;
  const exponent = store.currency_exponent;
  const keys = useFormKeys(cardAdjustKeys);
  const [amount, setAmount] = useState("");
  const [reason, setReason] = useState("");
  const [note, setNote] = useState<{ error: boolean; text: string } | null>(null);
  const adjust = useMutation({
    gcTime: 0,
    mutationFn: (body: components["schemas"]["CardAdjustBody"]) =>
      apiFetch<components["schemas"]["AdjustedOut"]>(`/api/gift-cards/${card.id}/adjust`, { method: "POST", json: body }),
  });
  const text = amount.trim();
  const size = parseMoney(text.replace(/^-/, ""), exponent);
  const minor = size === null ? 0 : text.startsWith("-") ? -size : size;
  const ready = minor !== 0 && reason.trim() !== "" && !adjust.isPending;

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!ready) return;
    setNote(null);
    const body = { amount_minor: minor, reason: reason.trim() };
    const sig = JSON.stringify([store.id, card.id, body.amount_minor, body.reason]);
    try {
      const entry = await adjust.mutateAsync({ ...body, idempotency_key: keys.send(sig) });
      keys.recorded(sig);
      setAmount("");
      setReason("");
      const at = entry.replayed_at;
      setNote({ error: false, text: at ? alreadyRecorded(at, store.timezone) : t("storedValue.adjusted") });
      onAdjusted(entry.balance_after);
    } catch (err) {
      if (isUnknownOutcome(err)) {
        keys.unanswered(sig); // the same entry sent again reuses the key
        setNote({ error: true, text: t("storedValue.adjustUnknown") });
        onUnsure();
        return;
      }
      keys.refused(sig);
      setNote({ error: true, text: apiErrorText(err) });
    }
  }

  return (
    <form onSubmit={submit} className="panel" aria-label={t("storedValue.adjust")} noValidate>
      <Field label={t("storedValue.adjustAmount")} error={text !== "" && size === null ? t("errors.amount_invalid") : undefined}>
        {(p) => <input {...p} dir="ltr" autoComplete="off" value={amount} onChange={(e) => setAmount(e.target.value)} />}
      </Field>
      <Field label={t("storedValue.reason")}>
        {(p) => <input {...p} dir="auto" maxLength={REASON_MAX} autoComplete="off" value={reason} onChange={(e) => setReason(e.target.value)} />}
      </Field>
      {note && <p role={note.error ? "alert" : "status"} className={note.error ? "form-error" : "form-note"}>{note.text}</p>}
      <button type="submit" className="btn btn--primary" disabled={!ready}>{t("storedValue.adjust")}</button>
    </form>
  );
}

function History({ id, money }: { id: string; money: (minor: number) => string }) {
  const { t, i18n } = useTranslation();
  const timezone = useAuth().me!.store.timezone;
  const query = useInfiniteQuery({
    queryKey: entriesKey(id),
    gcTime: 0,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) =>
      apiFetch<Entries>(`/api/gift-cards/${id}/entries${pageParam ? `?${new URLSearchParams({ cursor: pageParam })}` : ""}`),
    getNextPageParam: (last) => last.next_cursor,
  });
  const entries = query.data?.pages.flatMap((p) => p.entries) ?? [];
  return (
    <section aria-labelledby="card-history">
      <h2 id="card-history">{t("storedValue.history")}</h2>
      {query.isError && <p role="alert" className="form-error">{apiErrorText(query.error)}</p>}
      <div className="table-scroll">
        <table className="table">
          <thead>
            <tr>
              <th>{t("storedValue.col.when")}</th>
              <th>{t("storedValue.col.kind")}</th>
              <th className="num">{t("storedValue.col.amount")}</th>
              <th className="num">{t("storedValue.col.after")}</th>
              <th>{t("storedValue.reason")}</th>
            </tr>
          </thead>
          <tbody>
            {entries.map((e) => (
              <tr key={e.id}>
                <td>{formatDateTime(e.created_at, i18n.language, timezone)}</td>
                <td>{t(`storedValue.entry.${e.kind}`)}</td>
                <td className="num"><bdi dir="ltr">{money(e.amount_minor)}</bdi></td>
                <td className="num"><bdi dir="ltr">{money(e.balance_after)}</bdi></td>
                <td dir="auto">{e.reason}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {query.hasNextPage && (
        <button type="button" className="btn" disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>
          {t("app.loadMore")}
        </button>
      )}
    </section>
  );
}

/**
 * One card's status, balance and history, found by its code. The code is sent in a POST body,
 * cleared at once and not cached; everything after that names the card by its id.
 */
export function CardLookupPage() {
  const { t, i18n } = useTranslation();
  const { me, can } = useAuth();
  const store = me!.store;
  const queryClient = useQueryClient();
  const [code, setCode] = useState("");
  const [card, setCard] = useState<Card | null>(null);
  const [error, setError] = useState<string | null>(null);
  const lookup = useMutation({ gcTime: 0, mutationFn: lookupCard });
  const money = (minor: number) => formatMoney(minor, store.currency_exponent, store.currency_code, i18n.language);
  const refresh = (id: string) => void queryClient.invalidateQueries({ queryKey: entriesKey(id) });

  async function find(e: FormEvent) {
    e.preventDefault();
    const typed = code.trim();
    if (typed === "" || lookup.isPending) return;
    setCode("");
    setCard(null);
    setError(null);
    try {
      setCard(await lookup.mutateAsync(typed));
    } catch (err) {
      setError(apiErrorText(err));
    } finally {
      lookup.reset();
    }
  }

  return (
    <section aria-labelledby="lookup-title">
      <h1 id="lookup-title">{t("storedValue.lookupTitle")}</h1>
      <form onSubmit={find} className="toolbar" role="search">
        <Field label={t("storedValue.code")}>
          {(p) => <input {...p} dir="ltr" autoComplete="off" spellCheck={false} value={code} onChange={(e) => setCode(e.target.value)} />}
        </Field>
        <button type="submit" className="btn btn--primary" disabled={lookup.isPending || code.trim() === ""}>{t("storedValue.check")}</button>
      </form>
      {error && <p role="alert" className="form-error">{error}</p>}
      {card && (
        <div key={card.id}>
          <CardSummary card={card} money={money}
            expiry={card.expires_at ? formatDateTime(card.expires_at, i18n.language, store.timezone) : undefined} />
          {can("gift_cards.manage") && (
            <>
              <BlockForm key={card.status} card={card} onChange={setCard} />
              {card.status !== "inactive" && (
                <AdjustForm card={card} onUnsure={() => refresh(card.id)}
                  onAdjusted={(balance) => {
                    setCard({ ...card, balance_minor: balance });
                    refresh(card.id);
                  }} />
              )}
              <History id={card.id} money={money} />
            </>
          )}
        </div>
      )}
    </section>
  );
}
