import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { ApiError, apiFetch } from "../../api/client";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { useMounted } from "../../lib/useMounted";
import { ALWAYS, receiptKey } from "./receiptData";
import type { Receipt } from "./types";

/** The number on the supplier's paper. It has its own version: colleagues may type it too. */
export function DeliveryNote({ receipt }: { receipt: Receipt }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const mounted = useMounted();
  const [text, setText] = useState<string | null>(null);
  const [theirs, setTheirs] = useState<string | null>(null);

  const save = useMutation({
    ...ALWAYS,
    mutationFn: async (document: string | null): Promise<{ now: Receipt; changed: boolean }> => {
      const path = `/api/goods-in/${receipt.id}`;
      try {
        return { now: await apiFetch<Receipt>(`${path}/document`, { method: "PUT", json: { supplier_document: document, version: receipt.version } }), changed: false };
      } catch (e) {
        if (!(e instanceof ApiError) || e.code !== "receipt_changed") throw e;
        return { now: await apiFetch<Receipt>(path), changed: true };
      }
    },
    onSuccess: ({ now, changed }) => {
      if (!mounted.current) return;
      queryClient.setQueryData(receiptKey(receipt.id), now);
      setTheirs(changed ? (now.supplier_document ?? t("goodsIn.noteNone")) : null);
      if (!changed) setText(null);
    },
  });
  function submit(e: FormEvent) {
    e.preventDefault();
    save.mutate(text!.trim() || null);
  }

  if (text === null) {
    return (
      <p className="banner__line">
        <span>{t("goodsIn.note")}: <strong dir="auto">{receipt.supplier_document ?? t("goodsIn.noteNone")}</strong></span>
        <button type="button" className="btn" aria-label={t("goodsIn.changeNamed", { name: t("goodsIn.note") })} onClick={() => setText(receipt.supplier_document ?? "")}>{t("goodsIn.change")}</button>
      </p>
    );
  }
  return (
    <form onSubmit={submit} className="receive">
      <Field label={t("goodsIn.note")}>
        {(p) => <input {...p} autoFocus dir="auto" autoComplete="off" maxLength={60} value={text} onChange={(e) => setText(e.target.value)} />}
      </Field>
      {theirs !== null && <p role="alert" className="form-error">{t("goodsIn.noteChanged", { now: theirs })}</p>}
      {save.isError && <p role="alert" className="form-error">{apiErrorText(save.error)}</p>}
      <div className="toolbar">
        <button type="submit" className="btn btn--primary" disabled={save.isPending}>{t("goodsIn.noteSave")}</button>
        <button type="button" className="btn" onClick={() => setText(null)}>{t("app.back")}</button>
      </div>
    </form>
  );
}
