import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { Field } from "../../components/Field";
import { localInputToIso } from "../../lib/datetime";
import { apiErrorText } from "../../lib/errors";
import { formatMoney } from "../../lib/format";
import type { Price, Prices } from "./types";

/** An amount as the shelf shows it, in the store's own number of decimals (no grouping). */
export function amountExample(exponent: number): string {
  return ({ 0: "1500", 2: "12.50", 3: "1.250" } as Record<number, string>)[exponent] ?? "12.50";
}

export function PricePanel({ productId }: { productId: string }) {
  const { t, i18n } = useTranslation();
  const { me, can } = useAuth();
  const queryClient = useQueryClient();
  const store = me!.store;
  const lang = i18n.resolvedLanguage ?? "en";
  const key = ["products", "prices", productId];

  const prices = useQuery({ queryKey: key, queryFn: () => apiFetch<Prices>(`/api/products/${productId}/prices`) });

  const [amount, setAmount] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [formError, setFormError] = useState<{ code: string; text: string } | null>(null);
  const [cancelError, setCancelError] = useState<string | null>(null);

  const refresh = () => queryClient.invalidateQueries({ queryKey: ["products"] });
  const schedule = useMutation({
    mutationFn: (body: { amount: string; effective_from: string | null; effective_to: string | null }) =>
      apiFetch<Price>(`/api/products/${productId}/prices`, { method: "POST", json: body }),
    onSuccess: () => {
      setAmount("");
      setFrom("");
      setTo("");
      setFormError(null);
      return refresh();
    },
    onError: (e) => setFormError({ code: (e as { code?: string }).code ?? "", text: apiErrorText(e) }),
  });
  const cancel = useMutation({
    mutationFn: (id: string) => apiFetch<Price>(`/api/prices/${id}/cancel`, { method: "POST" }),
    onSuccess: () => {
      setCancelError(null);
      return refresh();
    },
    onError: (e) => setCancelError(apiErrorText(e)),
  });

  const money = (minor: number) => formatMoney(minor, store.currency_exponent, store.currency_code, lang);
  const when = (iso: string) =>
    new Intl.DateTimeFormat(lang, { dateStyle: "medium", timeStyle: "short", timeZone: store.timezone }).format(new Date(iso));
  const isFuture = (p: Price) => p.cancelled_at === null && new Date(p.effective_from).getTime() > Date.now();

  const submit = (e: FormEvent) => {
    e.preventDefault();
    // The amount goes to the server exactly as typed; only the server parses money.
    schedule.mutate({ amount: amount.trim(), effective_from: localInputToIso(from), effective_to: localInputToIso(to) });
  };

  const amountInvalid = formError?.code === "invalid_amount";
  const fromInvalid = formError?.code === "effective_in_past" || formError?.code === "invalid_period";
  const toInvalid = formError?.code === "invalid_period";
  const zoneHint = t("products.prices.timeZoneHint", { zone: Intl.DateTimeFormat().resolvedOptions().timeZone });

  return (
    <section className="card section" aria-labelledby="prices-title">
      <h2 id="prices-title">{t("products.prices.title")}</h2>
      {prices.isError && <p role="alert" className="form-error">{apiErrorText(prices.error)}</p>}
      {prices.data && (
        <>
          <p>
            <strong>{t("products.prices.current")}: </strong>
            {prices.data.current ? money(prices.data.current.amount_minor) : t("products.prices.noCurrent")}
          </p>
          <h3>{t("products.prices.history")}</h3>
          {prices.data.history.length === 0 ? (
            <p>{t("products.prices.noHistory")}</p>
          ) : (
            <table className="table">
              <thead>
                <tr>
                  <th className="num">{t("products.prices.amount")}</th>
                  <th>{t("products.prices.from")}</th>
                  <th>{t("products.prices.to")}</th>
                  <th>{t("products.prices.setBy")}</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {prices.data.history.map((p) => {
                  const cancelled = p.cancelled_at !== null;
                  return (
                    <tr key={p.id} className={cancelled ? "price--cancelled" : undefined}>
                      <td className="num">{cancelled ? <del>{money(p.amount_minor)}</del> : money(p.amount_minor)}</td>
                      <td>{when(p.effective_from)}</td>
                      <td>{p.effective_to ? when(p.effective_to) : t("products.prices.openEnded")}</td>
                      <td dir="auto">{p.created_by_username ?? "—"}</td>
                      <td>
                        {cancelled && <span className="badge">{t("products.prices.cancelled")}</span>}
                        {isFuture(p) && can("prices.edit") && (
                          <button type="button" className="btn" disabled={cancel.isPending} onClick={() => cancel.mutate(p.id)}>
                            {t("products.prices.cancel")}
                          </button>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
          {cancelError && <p role="alert" className="form-error">{cancelError}</p>}
        </>
      )}

      {can("prices.edit") && (
        <form onSubmit={submit} noValidate aria-label={t("products.prices.schedule")}>
          <h3>{t("products.prices.schedule")}</h3>
          <Field label={t("products.prices.amount")} hint={t("products.prices.amountHint", { example: amountExample(store.currency_exponent) })} invalid={amountInvalid}>
            {(p) => <input {...p} dir="ltr" inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} />}
          </Field>
          <Field label={t("products.prices.effectiveFrom")} hint={zoneHint} invalid={fromInvalid}>
            {(p) => <input {...p} type="datetime-local" value={from} onChange={(e) => setFrom(e.target.value)} />}
          </Field>
          <Field label={t("products.prices.effectiveTo")} hint={zoneHint} invalid={toInvalid}>
            {(p) => <input {...p} type="datetime-local" value={to} onChange={(e) => setTo(e.target.value)} />}
          </Field>
          {formError && <p role="alert" className="form-error">{formError.text}</p>}
          <button type="submit" className="btn btn--primary" disabled={schedule.isPending || amount.trim() === ""}>
            {schedule.isPending ? t("products.prices.submitting") : t("products.prices.submit")}
          </button>
        </form>
      )}
    </section>
  );
}
