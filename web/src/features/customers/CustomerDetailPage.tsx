import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Link, useParams } from "react-router-dom";
import { apiFetch } from "../../api/client";
import type { components } from "../../api/schema";
import { useAuth } from "../../app/auth";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { alreadyRecorded } from "../../lib/alreadyRecorded";
import { apiErrorText } from "../../lib/errors";
import { formatDateTime, formatMoney } from "../../lib/format";
import { isUnknownOutcome } from "../../lib/outcome";
import { useFormKeys } from "../../lib/requestKeys";
import { adjustKeys } from "./adjustKey";
import { CustomerForm, type Customer, type CustomerPatch } from "./CustomerForm";

type History = components["schemas"]["HistoryPageOut"];
type Points = components["schemas"]["PointsPageOut"];

const REASON_MAX = 200;
const POINTS_MAX = 2 ** 31 - 1;
const WHOLE = /^-?[0-9]+$/;

const withCursor = (path: string, cursor: string | null) =>
  cursor ? `${path}?${new URLSearchParams({ cursor })}` : path;

function AdjustForm({ id, onDone }: { id: string; onDone: () => void }) {
  const { t } = useTranslation();
  const store = useAuth().me!.store;
  const keys = useFormKeys(adjustKeys);
  const [points, setPoints] = useState("");
  const [reason, setReason] = useState("");
  const [note, setNote] = useState<{ error: boolean; text: string } | null>(null);
  const adjust = useMutation({
    gcTime: 0,
    mutationFn: (body: components["schemas"]["AdjustBody"]) =>
      apiFetch<components["schemas"]["PointsAdjustedOut"]>(`/api/customers/${id}/points/adjust`, { method: "POST", json: body }),
  });
  const text = points.trim();
  const n = WHOLE.test(text) ? Number(text) : 0;
  const valid = n !== 0 && Math.abs(n) <= POINTS_MAX;
  const ready = valid && reason.trim() !== "" && !adjust.isPending;

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!ready) return;
    setNote(null);
    const body = { points: n, reason: reason.trim() };
    const sig = JSON.stringify([store.id, id, body.points, body.reason]);
    try {
      const entry = await adjust.mutateAsync({ ...body, idempotency_key: keys.send(sig) });
      keys.recorded(sig);
      setPoints("");
      setReason("");
      const at = entry.replayed_at;
      setNote({ error: false, text: at ? alreadyRecorded(at, store.timezone) : t("customers.adjusted") });
      onDone();
    } catch (err) {
      if (isUnknownOutcome(err)) {
        keys.unanswered(sig); // the same entry sent again reuses the key
        setNote({ error: true, text: t("customers.adjustUnknown") });
        onDone();
        return;
      }
      keys.refused(sig);
      setNote({ error: true, text: apiErrorText(err) });
    }
  }

  return (
    <form onSubmit={submit} className="panel" aria-label={t("customers.adjust")} noValidate>
      <Field label={t("customers.adjustPoints")} error={text !== "" && !valid ? t("errors.points_invalid") : undefined}>
        {(p) => <input {...p} dir="ltr" autoComplete="off" value={points} onChange={(e) => setPoints(e.target.value)} />}
      </Field>
      <Field label={t("customers.reason")}>
        {(p) => <input {...p} dir="auto" maxLength={REASON_MAX} autoComplete="off" value={reason} onChange={(e) => setReason(e.target.value)} />}
      </Field>
      {note && <p role={note.error ? "alert" : "status"} className={note.error ? "form-error" : "form-note"}>{note.text}</p>}
      <div className="toolbar">
        <button type="submit" className="btn btn--primary" disabled={!ready}>{t("customers.adjust")}</button>
      </div>
    </form>
  );
}

function PointsSection({ id, canAdjust }: { id: string; canAdjust: boolean }) {
  const { t, i18n } = useTranslation();
  const store = useAuth().me!.store;
  const query = useInfiniteQuery({
    queryKey: ["customers", id, "points"],
    gcTime: 0,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => apiFetch<Points>(withCursor(`/api/customers/${id}/points`, pageParam)),
    getNextPageParam: (last) => last.next_cursor,
  });
  const entries = query.data?.pages.flatMap((p) => p.entries) ?? [];
  return (
    <section aria-labelledby="customer-points">
      <h2 id="customer-points">{t("customers.points")}</h2>
      {query.isError && <p role="alert" className="form-error">{apiErrorText(query.error)}</p>}
      {query.data && <p>{t("customers.balance", { count: query.data.pages[0].balance })}</p>}
      {canAdjust && <AdjustForm id={id} onDone={() => void query.refetch()} />}
      <div className="table-scroll">
        <table className="table">
          <thead>
            <tr>
              <th>{t("customers.col.when")}</th>
              <th>{t("customers.col.kind")}</th>
              <th className="num">{t("customers.col.points")}</th>
              <th className="num">{t("customers.col.after")}</th>
              <th>{t("customers.reason")}</th>
            </tr>
          </thead>
          <tbody>
            {entries.map((e) => (
              <tr key={e.id}>
                <td>{formatDateTime(e.created_at, i18n.language, store.timezone)}</td>
                <td>{t(`customers.kind.${e.kind}`)}</td>
                <td className="num"><bdi dir="ltr">{e.points > 0 ? `+${e.points}` : e.points}</bdi></td>
                <td className="num"><bdi dir="ltr">{e.balance_after}</bdi></td>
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

function HistorySection({ id }: { id: string }) {
  const { t, i18n } = useTranslation();
  const store = useAuth().me!.store;
  const query = useInfiniteQuery({
    queryKey: ["customers", id, "history"],
    gcTime: 0,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => apiFetch<History>(withCursor(`/api/customers/${id}/history`, pageParam)),
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = query.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <section aria-labelledby="customer-history">
      <h2 id="customer-history">{t("customers.history")}</h2>
      {query.isError && <p role="alert" className="form-error">{apiErrorText(query.error)}</p>}
      {query.isSuccess && items.length === 0 && <p>{t("customers.noHistory")}</p>}
      {items.length > 0 && (
        <div className="table-scroll">
          <table className="table">
            <thead>
              <tr>
                <th>{t("customers.col.when")}</th>
                <th>{t("customers.col.receipt")}</th>
                <th className="num">{t("customers.col.total")}</th>
              </tr>
            </thead>
            <tbody>
              {items.map((s) => (
                <tr key={s.sale_id}>
                  <td>{formatDateTime(s.occurred_at, i18n.language, store.timezone)}</td>
                  <td><bdi dir="ltr">{s.receipt_code}</bdi></td>
                  <td className="num"><bdi dir="ltr">{formatMoney(s.total_minor, store.currency_exponent, store.currency_code, i18n.language)}</bdi></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {query.hasNextPage && (
        <button type="button" className="btn" disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>
          {t("app.loadMore")}
        </button>
      )}
    </section>
  );
}

function DeleteDialog({ onDelete, onClose }: { onDelete: (reason: string) => Promise<unknown>; onClose: () => void }) {
  const { t } = useTranslation();
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (reason.trim() === "" || busy) return;
    setBusy(true);
    setError(null);
    try {
      await onDelete(reason.trim());
      onClose();
    } catch (err) {
      setBusy(false);
      setError(apiErrorText(err));
    }
  }
  return (
    <Dialog title={t("customers.delete")} onClose={onClose}>
      <form onSubmit={submit}>
        <p>{t("customers.deleteExplain")}</p>
        <Field label={t("customers.reason")}>
          {(p) => <input {...p} data-autofocus dir="auto" maxLength={REASON_MAX} autoComplete="off" value={reason} onChange={(e) => setReason(e.target.value)} />}
        </Field>
        {error && <p role="alert" className="form-error">{error}</p>}
        <div className="toolbar">
          <button type="submit" className="btn btn--primary" disabled={reason.trim() === "" || busy}>{t("customers.deleteConfirm")}</button>
          <button type="button" className="btn" onClick={onClose}>{t("customers.cancel")}</button>
        </div>
      </form>
    </Dialog>
  );
}

/** Saves the export as a file from memory: no URL ever holds the personal data. */
function download(data: unknown, filename: string) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}

export function CustomerDetailPage() {
  const { t } = useTranslation();
  const { id = "" } = useParams();
  const { can } = useAuth();
  const queryClient = useQueryClient();
  const [panel, setPanel] = useState<"edit" | "delete" | null>(null);
  const key = ["customers", id];
  const query = useQuery({ queryKey: key, gcTime: 0, queryFn: () => apiFetch<Customer>(`/api/customers/${id}`) });
  const exporting = useMutation({
    gcTime: 0,
    mutationFn: () => apiFetch<unknown>(`/api/customers/${id}/export`, { method: "POST" }),
    onSuccess: (data) => download(data, `customer-${id}.json`),
  });
  const customer = query.data;
  const manage = can("customers.manage") && customer !== undefined && !customer.deleted;

  async function save(patch: CustomerPatch) {
    queryClient.setQueryData(key, await apiFetch<Customer>(`/api/customers/${id}`, { method: "PUT", json: patch }));
  }
  async function remove(reason: string) {
    queryClient.setQueryData(key, await apiFetch<Customer>(`/api/customers/${id}/delete`, { method: "POST", json: { reason } }));
    void queryClient.invalidateQueries({ queryKey: [...key, "points"] });
  }

  return (
    <section aria-labelledby="customer-title">
      <p><Link to="/customers">{t("app.back")}</Link></p>
      <h1 id="customer-title" dir="auto">{customer ? customer.name ?? t("customers.noName") : t("customers.title")}</h1>
      {query.isPending && <p role="status">{t("app.loading")}</p>}
      {query.isError && <p role="alert" className="form-error">{apiErrorText(query.error)}</p>}
      {customer && (
        <>
          {customer.deleted && <p>{t("customers.deleted")}</p>}
          {!customer.deleted && panel !== "edit" && (
            <dl>
              <dt>{t("customers.phone")}</dt>
              <dd>{customer.phone ? <bdi dir="ltr">{customer.phone}</bdi> : "–"}</dd>
              <dt>{t("customers.email")}</dt>
              <dd>{customer.email ? <bdi dir="ltr">{customer.email}</bdi> : "–"}</dd>
              <dt>{t("customers.card")}</dt>
              <dd>{customer.card_code ? <bdi dir="ltr">{customer.card_code}</bdi> : "–"}</dd>
              <dt>{t("customers.emailReceipts")}</dt>
              <dd>{t(customer.email_receipts ? "customers.yes" : "customers.no")}</dd>
              <dt>{t("customers.marketing")}</dt>
              <dd>{t(customer.marketing_consent ? "customers.yes" : "customers.no")}</dd>
            </dl>
          )}
          {manage && panel === "edit" && <CustomerForm customer={customer} onSave={save} onClose={() => setPanel(null)} />}
          {manage && panel !== "edit" && (
            <div className="toolbar">
              <button type="button" className="btn" onClick={() => setPanel("edit")}>{t("customers.edit")}</button>
              <button type="button" className="btn" disabled={exporting.isPending} onClick={() => exporting.mutate()}>{t("customers.export")}</button>
              <button type="button" className="btn" onClick={() => setPanel("delete")}>{t("customers.delete")}</button>
            </div>
          )}
          {exporting.isError && <p role="alert" className="form-error">{apiErrorText(exporting.error)}</p>}
          {manage && panel === "delete" && <DeleteDialog onDelete={remove} onClose={() => setPanel(null)} />}
          <PointsSection key={`points-${id}`} id={id} canAdjust={manage} />
          <HistorySection key={`history-${id}`} id={id} />
        </>
      )}
    </section>
  );
}
