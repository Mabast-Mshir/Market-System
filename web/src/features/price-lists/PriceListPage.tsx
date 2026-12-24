import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { ApiError, apiFetch } from "../../api/client";
import type { components } from "../../api/schema";
import { useAuth } from "../../app/auth";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { CsvErrorTable } from "../../components/CsvErrorTable";
import { CsvUpload } from "../../components/CsvUpload";
import { alreadyRecorded } from "../../lib/alreadyRecorded";
import { apiErrorText } from "../../lib/errors";
import { formatDateTime, formatMoney } from "../../lib/format";
import { isUnknownOutcome } from "../../lib/outcome";
import { useFormKeys } from "../../lib/requestKeys";
import { priceListKeys } from "./priceListKey";

type Check = components["schemas"]["PriceListCheck"];
type Result = components["schemas"]["PriceListResult"];

/** A list can hold 20,000 rows; the screen shows the first of them. */
const SHOWN = 200;

function form(file: File, fields: Record<string, string> = {}): FormData {
  const body = new FormData();
  body.append("file", file);
  for (const [name, value] of Object.entries(fields)) body.append(name, value);
  return body;
}

export function PriceListPage() {
  const { t, i18n } = useTranslation();
  const { me, can } = useAuth();
  const store = me!.store;
  const keys = useFormKeys(priceListKeys);
  const sigOf = (content: string) => JSON.stringify([store.id, content]);
  const qc = useQueryClient();
  const [file, setFile] = useState<File | null>(null);
  /** The server's newer verdict when apply finds the file invalid after a clean check. */
  const [stale, setStale] = useState<Check | null>(null);
  const [changed, setChanged] = useState(false);
  const [confirming, setConfirming] = useState(false);
  /** An earlier attempt at this file got no answer. */
  const [maybe, setMaybe] = useState(false);

  const check = useMutation({
    mutationFn: async (f: File) => {
      setMaybe(priceListKeys.isUnknown(sigOf(await f.text())));
      return apiFetch<Check>("/api/price-lists/check", { method: "POST", body: form(f) });
    },
    onSuccess: () => setStale(null),
  });
  const apply = useMutation({
    mutationFn: async ({ f, rows }: { f: File; rows: number }): Promise<Result | null> => {
      const sig = sigOf(await f.text());
      const batchId = keys.send(sig);
      try {
        const body = form(f, { batch_id: batchId, expected_rows: String(rows) });
        const stored = await apiFetch<Result>("/api/price-lists/apply", { method: "POST", body });
        keys.recorded(sig);
        setMaybe(false);
        return stored;
      } catch (e) {
        if (isUnknownOutcome(e)) keys.unanswered(sig);
        // An earlier attempt was stored, with other rows to change: its outcome is known now.
        else if (e instanceof ApiError && e.code === "idempotency_conflict") keys.recorded(sig);
        else keys.refused(sig);
        setMaybe(priceListKeys.isUnknown(sig));
        if (e instanceof ApiError && e.code === "price_list_changed") {
          setChanged(true);
          check.mutate(f);
          return null;
        }
        if (e instanceof ApiError && e.code === "price_list_invalid" && e.details) {
          setStale({ ...(e.details as Omit<Check, "changes">), changes: [] });
          return null;
        }
        throw e;
      }
    },
    onSuccess: (r) => {
      if (r) void qc.invalidateQueries({ queryKey: ["products"] });
    },
  });
  const cancel = useMutation({
    mutationFn: (batchId: string) =>
      apiFetch<{ cancelled: number }>(`/api/price-lists/${batchId}/cancel`, { method: "POST" }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["products"] }),
  });

  const result = apply.data ?? null;
  const report = stale ?? check.data;
  const busy = check.isPending || apply.isPending;
  const error = apply.error ?? check.error;
  const money = (minor: number) => formatMoney(minor, store.currency_exponent, store.currency_code, i18n.language);
  const when = (iso: string) => formatDateTime(iso, i18n.language, store.timezone);

  function pick(f: File | null) {
    setFile(f);
    setStale(null);
    setChanged(false);
    setMaybe(false);
    check.reset();
    apply.reset();
    cancel.reset();
    if (f) check.mutate(f);
  }

  return (
    <section aria-labelledby="price-list-title">
      <h1 id="price-list-title">{t("priceLists.title")}</h1>
      <p className="form-note">{t("priceLists.intro")}</p>
      <CsvUpload label={t("priceLists.file")} disabled={busy} onPick={pick} />
      {check.isPending && <p role="status" className="form-note">{t("priceLists.checking")}</p>}
      {error && <p role="alert" className="form-error">{apiErrorText(error)}</p>}
      {maybe && !result && (
        <p role="alert" className="form-error">
          {t("priceLists.maybeScheduled")}{" "}
          {can("catalogue.view") && <Link to="/prices/upcoming">{t("nav.upcomingPrices")}</Link>}
        </p>
      )}
      {changed && !result && <p role="alert" className="form-error">{t("errors.price_list_changed")}</p>}

      {report && !result && (
        <>
          {report.errors.length > 0 && (
            <>
              <p role="alert" className="form-error">{t("priceLists.invalid", { count: report.errors.length })}</p>
              <CsvErrorTable errors={report.errors} />
            </>
          )}
          {report.changes.length > 0 && (
            <>
              <div className="table-scroll">
                <table className="table">
                  <thead>
                    <tr>
                      <th>{t("priceLists.col.sku")}</th>
                      <th className="num">{t("priceLists.col.current")}</th>
                      <th className="num">{t("priceLists.col.new")}</th>
                      <th>{t("priceLists.col.from")}</th>
                      <th>{t("priceLists.col.to")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.changes.slice(0, SHOWN).map((c, i) => (
                      <tr key={i}>
                        <td dir="ltr">{c.sku}</td>
                        <td className="num">{c.current_minor === null ? "—" : money(c.current_minor)}</td>
                        <td className="num">{money(c.new_minor)}</td>
                        <td>{when(c.effective_from)}</td>
                        <td>{c.effective_to ? when(c.effective_to) : "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {report.changes.length > SHOWN && (
                <p className="form-note">{t("priceLists.more", { count: report.changes.length - SHOWN })}</p>
              )}
            </>
          )}
          <p>
            <button
              type="button"
              className="btn btn--primary"
              disabled={!file || busy || report.errors.length > 0 || report.changes.length === 0}
              onClick={() => {
                setChanged(false);
                if (file) apply.mutate({ f: file, rows: report.rows });
              }}
            >
              {t("priceLists.schedule", { count: report.changes.length })}
            </button>
          </p>
        </>
      )}

      {result && (
        <div className="section">
          <p role="status">
            {result.replayed_at ? alreadyRecorded(result.replayed_at, store.timezone) : t("priceLists.scheduled", { count: result.scheduled })}
          </p>
          <p>{t("priceLists.batch")} <bdi dir="ltr">{result.batch_id}</bdi></p>
          {cancel.data ? (
            <p role="status">{t("priceLists.cancelled", { count: cancel.data.cancelled })}</p>
          ) : (
            <button type="button" className="btn" disabled={cancel.isPending} onClick={() => setConfirming(true)}>
              {t("priceLists.cancel")}
            </button>
          )}
          {cancel.isError && <p role="alert" className="form-error">{apiErrorText(cancel.error)}</p>}
        </div>
      )}
      {confirming && result && (
        <ConfirmDialog
          title={t("priceLists.cancel")}
          message={t("priceLists.cancelConfirm")}
          confirm={t("priceLists.cancel")}
          onConfirm={() => cancel.mutate(result.batch_id)}
          onClose={() => setConfirming(false)}
        />
      )}
    </section>
  );
}
