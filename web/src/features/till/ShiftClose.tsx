import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { ApiError, apiFetch } from "../../api/client";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { amountExample, parseMoney } from "../../lib/format";
import { shiftKey, useTillSettings, type Shift } from "./api";
import { countsBody, countsTotal } from "./counts";
import { DenominationCounts } from "./DenominationCounts";
import { printWithBodyClass } from "./printDoc";
import { ShiftSlip } from "./ShiftSlip";
import { useTillMoney, useTillSession } from "./useTillSession";

/**
 * A blind count by denomination: nothing here asks for or shows the drawer's expected cash
 * until the close request returns it.
 */
export function ShiftClose() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const money = useTillMoney();
  const { device, user } = useTillSession();
  const exponent = device.store.currency_exponent;
  const [amount, setAmount] = useState("");
  const settings = useTillSettings(true);
  const [counts, setCounts] = useState<Record<number, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<Shift | null>(null);
  const mutation = useMutation({
    mutationFn: (body: { counts: Record<string, number> } | { counted_minor: number }) =>
      apiFetch<Shift>("/api/shifts/current/close", { method: "POST", json: body }),
  });

  if (result) {
    const done = () => {
      queryClient.setQueryData(shiftKey, null);
      navigate("/till");
    };
    const rows: [string, number | null][] = [
      [t("till.close.expected"), result.expected_minor],
      [t("till.close.counted"), result.counted_minor],
      [t("till.close.variance"), result.variance_minor],
    ];
    return (
      <>
        <section className="till-card till-result" aria-labelledby="till-result-title">
          <h1 id="till-result-title">{t("till.close.resultTitle")}</h1>
          <dl className="till-result__figures">
            {rows.map(([label, value]) => (
              <div key={label}>
                <dt>{label}</dt>
                <dd dir="ltr" className={label === t("till.close.variance") && value !== 0 ? "till-result__off" : undefined}>
                  {value === null ? "—" : money(value)}
                </dd>
              </div>
            ))}
          </dl>
          <div className="toolbar">
            <button type="button" className="btn till-btn" onClick={() => printWithBodyClass("printing-shift-slip")}>{t("till.close.print")}</button>
            <button type="button" className="btn btn--primary till-btn" onClick={done}>{t("till.close.done")}</button>
          </div>
        </section>
        <ShiftSlip shift={result} till={device.till} cashier={user?.display_name ?? ""} timezone={user?.store.timezone} />
      </>
    );
  }

  if (settings.isPending) return <p role="status" className="center-note">{t("till.loading")}</p>;
  if (settings.isError) return <p role="alert" className="form-error">{apiErrorText(settings.error)}</p>;
  const denominations = settings.data.denominations;

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    let body: { counts: Record<string, number> } | { counted_minor: number };
    if (denominations.length > 0) {
      if (countsTotal(denominations, counts) === null) return setError(t("errors.amount_invalid"));
      body = { counts: countsBody(denominations, counts) };
    } else {
      const minor = parseMoney(amount, exponent);
      if (minor === null) return setError(t("till.amountInvalid", { example: amountExample(exponent) }));
      body = { counted_minor: minor };
    }
    try {
      setResult(await mutation.mutateAsync(body));
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 401)) setError(apiErrorText(err));
    }
  }

  return (
    <form className="till-card till-close" onSubmit={submit}>
      <h1>{t("till.close.title")}</h1>
      {denominations.length === 0 ? (
        <>
          <p>{t("till.close.amountHelp")}</p>
          <Field label={t("till.close.amount")} hint={amountExample(exponent)}>
            {(p) => <input {...p} inputMode="decimal" autoComplete="off" dir="ltr" value={amount} onChange={(e) => setAmount(e.target.value)} />}
          </Field>
        </>
      ) : (
        <>
          <p>{t("till.close.help")}</p>
          <DenominationCounts denominations={denominations} counts={counts} onChange={setCounts} />
        </>
      )}
      {error && <p role="alert" className="form-error">{error}</p>}
      <button type="submit" className="btn btn--primary till-btn" disabled={mutation.isPending}>
        {mutation.isPending ? t("till.close.submitting") : t("till.close.submit")}
      </button>
    </form>
  );
}
