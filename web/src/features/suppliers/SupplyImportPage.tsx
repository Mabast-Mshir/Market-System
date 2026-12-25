import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { ApiError, apiFetch } from "../../api/client";
import type { components } from "../../api/schema";
import { useAuth } from "../../app/auth";
import { CsvErrorTable } from "../../components/CsvErrorTable";
import { CsvUpload } from "../../components/CsvUpload";
import { alreadyRecorded } from "../../lib/alreadyRecorded";
import { apiErrorText } from "../../lib/errors";
import { isUnknownOutcome } from "../../lib/outcome";
import { useFormKeys } from "../../lib/requestKeys";
import { supplyImportKeys } from "./supplyImportKey";
import { timeoutSignal } from "../../lib/timeoutSignal";
import { ALWAYS } from "../goods-in/receiptData";
import { refreshSupply } from "./refreshSupply";

/** The server reads up to 100,000 lines: longer than any other save, but not for ever. */
const IMPORT_MS = 5 * 60_000;

type Check = components["schemas"]["SupplyCheck"];
type Result = components["schemas"]["SupplyImportResult"];

const COUNTS = ["offers_added", "offers_changed", "levels_changed", "expiry_changed"] as const;
type Changes = Record<(typeof COUNTS)[number], number>;
const NO_CHANGES: Changes = { offers_added: 0, offers_changed: 0, levels_changed: 0, expiry_changed: 0 };

/** A file as it was when picked: checking and importing send the same bytes, whatever is saved
 *  over it on the disk meanwhile. `content` names it in the key slot. */
type Picked = { copy: File; content: string };
class Unreadable extends Error {}
async function read(file: File): Promise<Picked> {
  let bytes: ArrayBuffer;
  try {
    bytes = await file.arrayBuffer();
  } catch {
    throw new Unreadable();
  }
  return { copy: new File([bytes], file.name, { type: file.type }), content: new TextDecoder().decode(bytes) };
}

function form(file: File, fields: Record<string, string> = {}): FormData {
  const body = new FormData();
  body.append("file", file);
  for (const [name, value] of Object.entries(fields)) body.append(name, value);
  return body;
}

function Counts({ rows, changes }: { rows: number; changes: Changes }) {
  const { t } = useTranslation();
  return (
    <dl className="counts">
      <div><dt>{t("import.rows")}</dt><dd>{rows}</dd></div>
      {COUNTS.map((c) => <div key={c}><dt>{t(`supplyImport.${c}`)}</dt><dd>{changes[c]}</dd></div>)}
    </dl>
  );
}

export function SupplyImportPage() {
  const { t } = useTranslation();
  const store = useAuth().me!.store;
  const queryClient = useQueryClient();
  const keys = useFormKeys(supplyImportKeys);
  const sigOf = (content: string) => JSON.stringify([store.id, content]);
  const [picked, setPicked] = useState<Picked | null>(null);
  const outcome = useRef<HTMLDivElement>(null);
  /** The server's newer verdict, when applying finds errors after a clean check. */
  const [stale, setStale] = useState<Check | null>(null);
  const [changed, setChanged] = useState(false);
  /** An earlier attempt at this file got no answer. */
  const [maybe, setMaybe] = useState(false);

  const check = useMutation({
    ...ALWAYS,
    mutationFn: async (from: File | Picked) => {
      const p = from instanceof File ? await read(from) : from;
      setPicked(p);
      setMaybe(supplyImportKeys.isUnknown(sigOf(p.content)));
      return apiFetch<Check>("/api/supply/import/check", { method: "POST", body: form(p.copy), signal: timeoutSignal(IMPORT_MS) });
    },
    onSuccess: () => setStale(null),
  });
  const apply = useMutation({
    ...ALWAYS,
    mutationFn: async ({ p, rows }: { p: Picked; rows: number }): Promise<Result | null> => {
      const sig = sigOf(p.content);
      const batchId = keys.send(sig);
      try {
        const body = form(p.copy, { batch_id: batchId, expected_rows: String(rows) });
        const stored = await apiFetch<Result>("/api/supply/import/apply", { method: "POST", body, signal: timeoutSignal(IMPORT_MS) });
        keys.recorded(sig);
        setMaybe(false);
        return stored;
      } catch (e) {
        if (isUnknownOutcome(e)) keys.unanswered(sig);
        // An earlier attempt was recorded for a file like this one: its outcome is known now.
        else if (e instanceof ApiError && e.code === "idempotency_conflict") keys.recorded(sig);
        else keys.refused(sig);
        setMaybe(supplyImportKeys.isUnknown(sig));
        if (e instanceof ApiError && e.code === "supply_import_changed") {
          setChanged(true);
          check.mutate(p);
          return null;
        }
        if (e instanceof ApiError && e.code === "supply_import_invalid" && e.details) {
          setStale({ ...NO_CHANGES, ...(e.details as Pick<Check, "rows" | "errors">) });
          return null;
        }
        throw e;
      }
    },
    onSuccess: (r) => {
      if (!r) return;
      void refreshSupply(queryClient);
    },
  });

  const result = apply.data ?? null;
  const report = stale ?? check.data;
  const busy = check.isPending || apply.isPending;
  const error = apply.error ?? check.error;
  const changesAnything = report !== undefined && COUNTS.some((c) => report[c] > 0);

  useEffect(() => {
    if (result) outcome.current?.focus(); // the Import button is gone
  }, [result]);

  function pick(f: File | null) {
    setPicked(null);
    setStale(null);
    setChanged(false);
    setMaybe(false);
    check.reset();
    apply.reset();
    if (f) check.mutate(f);
  }

  return (
    <section aria-labelledby="supply-import-title" className="section">
      <h1 id="supply-import-title">{t("supplyImport.title")}</h1>
      <p>{t("supplyImport.intro")}</p>
      <p><a className="btn" href="/api/supply/export" download>{t("supplyImport.export")}</a></p>
      <ul className="form-note notes">
        <li>{t("supplyImport.template")}</li>
        <li>{t("supplyImport.units")}</li>
        <li>{t("supplyImport.emptyCells")}</li>
        <li>{t("supplyImport.closed")}</li>
      </ul>
      <CsvUpload label={t("import.file")} disabled={busy} onPick={pick} />
      {picked && <p className="form-note"><bdi>{picked.copy.name}</bdi></p>}
      {check.isPending && <p role="status" className="form-note">{t("import.checking")}</p>}
      {error && (
        <p role="alert" className="form-error">
          {error instanceof Unreadable ? t("supplyImport.unreadable") : apiErrorText(error)}
        </p>
      )}
      {check.isError && picked && (
        <p><button type="button" className="btn" onClick={() => check.mutate(picked)}>{t("supplyImport.checkAgain")}</button></p>
      )}
      {maybe && !result && <p role="alert" className="form-error">{t("supplyImport.maybe")}</p>}
      {changed && !result && <p role="alert" className="form-error">{t("errors.supply_import_changed")}</p>}

      {report && !result && (
        <>
          {report.errors.length > 0 ? (
            <>
              <p role="alert" className="form-error">{t("import.invalid", { count: report.errors.length })}</p>
              <CsvErrorTable errors={report.errors} />
            </>
          ) : (
            <>
              <h2>{t("supplyImport.changes")}</h2>
              <Counts rows={report.rows} changes={report} />
              {!changesAnything && !maybe && <p role="status" className="form-note">{t("supplyImport.nothing")}</p>}
            </>
          )}
          <p>
            <button
              type="button"
              className="btn btn--primary"
              // After an attempt without an answer the check may find nothing left to change, or
              // errors that the import itself caused: only sending it again tells what became of it.
              disabled={!picked || busy || !(maybe || (report.errors.length === 0 && changesAnything))}
              onClick={() => {
                setChanged(false);
                if (picked) apply.mutate({ p: picked, rows: report.rows });
              }}
            >
              {t(apply.isPending ? "import.importing" : "import.submit")}
            </button>
          </p>
        </>
      )}

      {result && (
        <>
          <div role="status" ref={outcome} tabIndex={-1}>
            {result.replayed_at ? (
              <p>{alreadyRecorded(result.replayed_at, store.timezone)}</p>
            ) : (
              <h2>{t("import.complete")}</h2>
            )}
          </div>
          <Counts rows={result.rows} changes={result} />
        </>
      )}
    </section>
  );
}
