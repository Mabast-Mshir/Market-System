import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch, ApiError } from "../../api/client";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { errorMessage } from "../../i18n";

type RowError = { line: number; column: string | null; code: string; message: string };
type Report = { valid: boolean; rows: number; creates: number; updates: number; price_changes: number; errors: RowError[] };

function upload(file: File, dryRun: boolean): Promise<Report> {
  const body = new FormData();
  body.append("file", file);
  return apiFetch<Report>(`/api/catalogue/import?dry_run=${dryRun}`, { method: "POST", body });
}

/** A dry run of an invalid file comes back as 422 import_invalid with the report in details. */
async function dryRun(file: File): Promise<Report> {
  try {
    return await upload(file, true);
  } catch (e) {
    if (e instanceof ApiError && e.code === "import_invalid" && e.details) return e.details as Report;
    throw e;
  }
}

function Counts({ report }: { report: Report }) {
  const { t } = useTranslation();
  return (
    <dl className="counts">
      <div><dt>{t("import.rows")}</dt><dd>{report.rows}</dd></div>
      <div><dt>{t("import.creates")}</dt><dd>{report.creates}</dd></div>
      <div><dt>{t("import.updates")}</dt><dd>{report.updates}</dd></div>
      <div><dt>{t("import.priceChanges")}</dt><dd>{report.price_changes}</dd></div>
    </dl>
  );
}

export function ImportPage() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [file, setFile] = useState<File | null>(null);

  const [stale, setStale] = useState<Report | null>(null);
  const check = useMutation({ mutationFn: dryRun, onSuccess: () => setStale(null) });
  const commit = useMutation({
    // The data can change between the check and the import; then the commit fails as
    // import_invalid with a fresh report, which replaces the one that said "valid".
    mutationFn: async (f: File): Promise<Report | null> => {
      try {
        return await upload(f, false);
      } catch (e) {
        if (e instanceof ApiError && e.code === "import_invalid" && e.details) {
          setStale(e.details as Report);
          return null;
        }
        throw e;
      }
    },
    onSuccess: (r) => {
      if (!r) return;
      void qc.invalidateQueries({ queryKey: ["products"] });
      void qc.invalidateQueries({ queryKey: ["stock"] });
    },
  });

  const report = stale ?? check.data;
  const done = commit.data ?? null;
  const busy = check.isPending || commit.isPending;
  const error = commit.error ?? check.error;

  function pick(f: File | null) {
    setFile(f);
    setStale(null);
    check.reset();
    commit.reset();
    if (f) check.mutate(f);
  }

  return (
    <section aria-labelledby="import-title" className="section">
      <div className="toolbar">
        <h1 id="import-title">{t("import.title")}</h1>
        <a className="btn" href="/api/catalogue/export.csv" download>{t("import.export")}</a>
      </div>
      <p className="form-note">{t("import.intro")}</p>
      <Field label={t("import.file")}>
        {(p) => (
          <input
            {...p}
            type="file"
            accept=".csv,text/csv"
            disabled={busy}
            onChange={(e) => {
              const f = e.currentTarget.files?.[0] ?? null;
              e.currentTarget.value = ""; // so picking the same file again fires onChange
              pick(f);
            }}
          />
        )}
      </Field>

      {check.isPending && <p role="status" className="form-note">{t("import.checking")}</p>}
      {error && <p role="alert" className="form-error">{apiErrorText(error)}</p>}

      {report && !done && (
        <>
          <h2>{t("import.preview")}</h2>
          <Counts report={report} />
          {report.valid ? (
            <p role="status" className="form-note">{t("import.valid")}</p>
          ) : (
            <>
              <p role="alert" className="form-error">{t("import.invalid", { count: report.errors.length })}</p>
              <table className="table">
                <thead>
                  <tr>
                    <th>{t("import.col.line")}</th>
                    <th>{t("import.col.column")}</th>
                    <th>{t("import.col.message")}</th>
                  </tr>
                </thead>
                <tbody>
                  {report.errors.map((e, i) => (
                    <tr key={i}>
                      <td dir="ltr">{e.line}</td>
                      <td dir="ltr">{e.column ?? "—"}</td>
                      <td dir="auto">{errorMessage(e)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </>
          )}
        </>
      )}

      {done && (
        <>
          <h2>{t("import.complete")}</h2>
          <Counts report={done} />
        </>
      )}

      <p>
        <button
          type="button"
          className="btn btn--primary"
          disabled={!file || !report?.valid || busy || Boolean(done)}
          onClick={() => file && commit.mutate(file)}
        >
          {commit.isPending ? t("import.importing") : t("import.submit")}
        </button>
      </p>
    </section>
  );
}
