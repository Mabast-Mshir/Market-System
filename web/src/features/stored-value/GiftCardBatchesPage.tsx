import { useMutation } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { ApiError, apiFetch } from "../../api/client";
import type { components } from "../../api/schema";
import { CsvUpload } from "../../components/CsvUpload";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";

type Batch = components["schemas"]["BatchOut"];

/**
 * Registers a batch of pre-printed gift cards, pasted or uploaded. The codes are secrets: they
 * go in the request body only, and an error names a code by its position, never by itself.
 */
export function GiftCardBatchesPage() {
  const { t } = useTranslation();
  const [name, setName] = useState("");
  const [codes, setCodes] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [registered, setRegistered] = useState<Batch | null>(null);
  const [error, setError] = useState<string | null>(null);
  const register = useMutation({
    gcTime: 0,
    mutationFn: (v: { name: string; codes: string[] } | { name: string; file: File }) => {
      if (!("file" in v)) return apiFetch<Batch>("/api/gift-cards/batches", { method: "POST", json: v });
      const body = new FormData();
      body.append("name", v.name);
      body.append("file", v.file);
      return apiFetch<Batch>("/api/gift-cards/batches/upload", { method: "POST", body });
    },
  });

  const list = codes.split("\n").map((c) => c.trim()).filter(Boolean);
  const ready = name.trim() !== "" && !register.isPending;

  function problem(e: unknown): string {
    if (!(e instanceof ApiError)) return apiErrorText(e);
    const { index, kind } = (e.details ?? {}) as { index?: number; kind?: string };
    if (index === undefined) return apiErrorText(e);
    const n = index + 1;
    if (e.code === "code_in_use" && kind) return t("storedValue.batches.inUse", { n, kind: t(`storedValue.batches.heldBy.${kind}`) });
    return t("storedValue.batches.atCode", { n, problem: apiErrorText(e) });
  }

  async function send(source: { codes: string[] } | { file: File }) {
    setError(null);
    setRegistered(null);
    try {
      setRegistered(await register.mutateAsync({ name: name.trim(), ...source }));
      setCodes("");
      setFile(null);
      setName("");
    } catch (e) {
      setError(problem(e));
    } finally {
      register.reset(); // drop the codes from the mutation's state
    }
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    if (ready && list.length > 0) void send({ codes: list });
  }

  return (
    <section aria-labelledby="batches-title">
      <h1 id="batches-title">{t("storedValue.batches.title")}</h1>
      <form onSubmit={submit} className="panel">
        <Field label={t("storedValue.batches.name")}>
          {(p) => <input {...p} dir="auto" maxLength={100} autoComplete="off" value={name} onChange={(e) => setName(e.target.value)} />}
        </Field>
        <Field label={t("storedValue.batches.codes")}>
          {(p) => <textarea {...p} dir="ltr" rows={10} autoComplete="off" spellCheck={false} value={codes} onChange={(e) => setCodes(e.target.value)} />}
        </Field>
        <button type="submit" className="btn btn--primary" disabled={!ready || list.length === 0}>{t("storedValue.batches.register")}</button>
        <CsvUpload label={t("storedValue.batches.file")} disabled={register.isPending} onPick={setFile} />
        {file && <p dir="auto">{file.name}</p>}
        <button type="button" className="btn" disabled={!ready || !file} onClick={() => file && void send({ file })}>
          {t("storedValue.batches.registerFile")}
        </button>
      </form>
      {error && <p role="alert" className="form-error">{error}</p>}
      {registered && <p role="status" className="form-note">{t("storedValue.batches.registered", { count: registered.card_count })}</p>}
    </section>
  );
}
