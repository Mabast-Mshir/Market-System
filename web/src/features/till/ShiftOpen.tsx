import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { ApiError, apiFetch } from "../../api/client";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { amountExample, parseMoney } from "../../lib/format";
import { shiftKey, useTillSettings, type OpenShift, type Shift } from "./api";
import { countsBody, countsTotal } from "./counts";
import { DenominationCounts } from "./DenominationCounts";
import { useTillSession } from "./useTillSession";

/** Opens the shift with the float counted by denomination (or one amount if none are set up). */
export function ShiftOpen() {
  const { t } = useTranslation();
  const { device } = useTillSession();
  const exponent = device.store.currency_exponent;
  const queryClient = useQueryClient();
  const settings = useTillSettings(true);
  const [counts, setCounts] = useState<Record<number, string>>({});
  const [amount, setAmount] = useState("");
  const [error, setError] = useState<string | null>(null);
  const mutation = useMutation({
    mutationFn: (body: { counts: Record<string, number> } | { opening_float_minor: number }) =>
      apiFetch<Shift>("/api/shifts/open", { method: "POST", json: body }),
    onSuccess: (shift) => {
      const { expected_minor: _e, counted_minor: _c, variance_minor: _v, ...open } = shift;
      void _e; void _c; void _v;
      queryClient.setQueryData<OpenShift | null>(shiftKey, open);
    },
  });

  if (settings.isPending) return <p role="status" className="center-note">{t("till.loading")}</p>;
  if (settings.isError) return <p role="alert" className="form-error">{apiErrorText(settings.error)}</p>;
  const denominations = settings.data.denominations;

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    let body: { counts: Record<string, number> } | { opening_float_minor: number };
    if (denominations.length > 0) {
      if (countsTotal(denominations, counts) === null) return setError(t("errors.amount_invalid"));
      body = { counts: countsBody(denominations, counts) };
    } else {
      const minor = parseMoney(amount, exponent);
      if (minor === null) return setError(t("till.amountInvalid", { example: amountExample(exponent) }));
      body = { opening_float_minor: minor };
    }
    try {
      await mutation.mutateAsync(body);
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 401)) setError(apiErrorText(err)); // 401: the lock screen
    }
  }

  return (
    <form className="till-card till-open" onSubmit={submit}>
      <h1>{t("till.open.title")}</h1>
      {denominations.length > 0 ? (
        <>
          <p>{t("till.open.countHelp")}</p>
          <DenominationCounts denominations={denominations} counts={counts} onChange={setCounts} />
        </>
      ) : (
        <>
          <p>{t("till.open.amountHelp")}</p>
          <Field label={t("till.open.float")} hint={amountExample(exponent)}>
            {(p) => (
              <input {...p} inputMode="decimal" autoComplete="off" dir="ltr" value={amount} onChange={(e) => setAmount(e.target.value)} />
            )}
          </Field>
        </>
      )}
      {error && <p role="alert" className="form-error">{error}</p>}
      <button type="submit" className="btn btn--primary till-btn" disabled={mutation.isPending}>
        {mutation.isPending ? t("till.open.submitting") : t("till.open.submit")}
      </button>
    </form>
  );
}
