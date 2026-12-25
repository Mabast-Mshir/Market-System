import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useNavigate } from "react-router-dom";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { isUnknownOutcome } from "../../lib/outcome";
import { useFormKeys } from "../../lib/requestKeys";
import { timeoutSignal } from "../../lib/timeoutSignal";
import { useMounted } from "../../lib/useMounted";
import { sendKeyed } from "../purchasing/orderKeys";
import { StatusBadge } from "../purchasing/StatusBadge";
import type { OrderPageOut, OrderStatus } from "../purchasing/types";
import { useAllSuppliers } from "../suppliers/useAllSuppliers";
import { goodsInKeys } from "./keys";
import { ALWAYS, READ_MS, receiptKey } from "./receiptData";
import type { Receipt, ReceiptPageOut, ReceiptSummary } from "./types";
import { useWords } from "./words";

type OrderRow = OrderPageOut["items"][number];

async function every<T>(path: string, pages: number): Promise<T[]> {
  const found: T[] = [];
  let cursor: string | null = null;
  do {
    const page: { items: T[]; next_cursor: string | null } = await apiFetch(cursor ? `${path}&cursor=${encodeURIComponent(cursor)}` : path);
    found.push(...page.items);
    cursor = page.next_cursor;
  } while (cursor && --pages > 0);
  return found;
}
const ordersIn = (status: OrderStatus, pages = Infinity) => every<OrderRow>(`/api/purchase-orders?limit=${pages === 1 ? 50 : 200}&status=${status}`, pages);
const drafts = () => every<ReceiptPageOut["items"][number]>("/api/goods-in?limit=200&status=draft", Infinity);

/** Which goods arrived: those of an order, or, for some users, goods nobody ordered here. */
export function StartReceiptPage() {
  const { t } = useTranslation();
  const { me, can } = useAuth();
  const words = useWords();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const mounted = useMounted();
  const keys = useFormKeys(goodsInKeys);
  const [filter, setFilter] = useState("");
  const [received, setReceived] = useState(false);
  const [supplier, setSupplier] = useState("");
  const [another, setAnother] = useState<OrderRow | null>(null);
  const withoutOrder = can("goods_in.no_order");
  const suppliers = useAllSuppliers(withoutOrder);

  const orders = useQuery({
    queryKey: ["orders", "to-receive"],
    queryFn: async () => (await Promise.all([ordersIn("partly_received"), ordersIn("sent")])).flat()
      .sort((a, b) => (a.expected_date ?? "9999").localeCompare(b.expected_date ?? "9999")),
    staleTime: 0,
    ...ALWAYS,
  });
  const late = useQuery({ queryKey: ["orders", "received-latest"], queryFn: () => ordersIn("received", 1), enabled: received, staleTime: 0, ...ALWAYS });
  const started = useQuery({ queryKey: ["goods-in", "list", "drafts"], queryFn: drafts, staleTime: 0, ...ALWAYS });

  const start = useMutation({
    ...ALWAYS,
    // The delivery's own id is the key: a second try after a lost answer finds the first one.
    mutationFn: (body: { supplier_id: string; order_id: string | null }) =>
      sendKeyed(keys, JSON.stringify([me!.store.id, "start", body]), (id) => apiFetch<Receipt>(`/api/goods-in/${id}`, { method: "PUT", json: body, signal: timeoutSignal(READ_MS) })),
    onSuccess: (receipt) => {
      void queryClient.invalidateQueries({ queryKey: ["goods-in", "list"] });
      if (!mounted.current) return;
      queryClient.setQueryData(receiptKey(receipt.id), receipt);
      void navigate(`/goods-in/${receipt.id}`, { replace: true });
    },
  });
  /** Nobody knows whether this one was started: only it can be tried until there is an answer. */
  const unsure = start.isError && isUnknownOutcome(start.error) ? start.variables : null;
  const blocked = (supplierId: string, orderId: string | null) =>
    start.isPending || (unsure !== null && (unsure.supplier_id !== supplierId || unsure.order_id !== orderId));
  const receive = (o: OrderRow) => start.mutate({ supplier_id: o.supplier_id, order_id: o.id });

  const term = filter.trim().toLowerCase();
  const all = [...(orders.data ?? []), ...(received ? (late.data ?? []) : [])];
  const shown = all.filter((o) => `${o.number} ${o.supplier_name} ${o.supplier_code}`.toLowerCase().includes(term));
  const draftOf = (o: OrderRow): ReceiptSummary | undefined => started.data?.find((r) => r.order_id === o.id);
  const error = orders.error ?? started.error ?? late.error;

  return (
    <section aria-labelledby="start-title">
      <p><Link to="/goods-in" className="row-link">{t("goodsIn.back")}</Link></p>
      <h1 id="start-title">{t("goodsIn.start.title")}</h1>
      {start.isError && (
        <p role="alert" className="form-error">{isUnknownOutcome(start.error) ? t("goodsIn.start.maybe") : apiErrorText(start.error)}</p>
      )}
      <h2 className="h-small">{t("goodsIn.start.choose")}</h2>
      <div className="receive">
        <Field label={t("goodsIn.start.filter")}>
          {(p) => <input {...p} type="search" dir="auto" autoComplete="off" value={filter} onChange={(e) => setFilter(e.target.value)} />}
        </Field>
      </div>
      {error && (
        <p role="alert" className="form-error">
          {apiErrorText(error)}{" "}
          <button type="button" className="btn" onClick={() => { void orders.refetch(); void started.refetch(); }}>{t("orders.tryAgain")}</button>
        </p>
      )}
      {(orders.isPending || started.isPending) && <p role="status" className="center-note">{t("app.loading")}</p>}
      {/* Not before it is known who has started already: an order is easily received twice. */}
      {orders.isSuccess && started.isSuccess && (
        <>
          {shown.length === 0 && <p>{t(term ? "goodsIn.start.noneFound" : "goodsIn.start.none")}</p>}
          <ul className="arrivals">
            {shown.map((o) => {
              const draft = draftOf(o);
              return (
                <li key={o.id}>
                  <div>
                    <strong dir="auto">{o.supplier_name}</strong> · <bdi dir="ltr" className="whole">{o.number}</bdi>{" "}
                    <StatusBadge status={o.status} closedShort={o.closed_short} />
                    {o.expected_date && <small className="line-note">{t("goodsIn.start.expected", { date: words.day(o.expected_date) })}</small>}
                    {draft && <small className="line-note line-note--warn">{t("goodsIn.start.already", { name: draft.created_by_name ?? "—" })}</small>}
                  </div>
                  <div className="row-actions">
                    {draft ? (
                      <>
                        <Link className="btn btn--primary" to={`/goods-in/${draft.id}`} aria-label={t("goodsIn.continueNamed", { name: o.number })}>{t("goodsIn.continue")}</Link>
                        <button type="button" className="btn" disabled={blocked(o.supplier_id, o.id)} onClick={() => setAnother(o)}>{t("goodsIn.start.another")}</button>
                      </>
                    ) : (
                      <button type="button" className="btn btn--primary" disabled={blocked(o.supplier_id, o.id)} aria-label={t("goodsIn.start.receiveNamed", { number: o.number })} onClick={() => receive(o)}>
                        {t("goodsIn.start.receive")}
                      </button>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        </>
      )}
      <label className="check">
        <input type="checkbox" checked={received} onChange={(e) => setReceived(e.target.checked)} />
        {t("goodsIn.start.closed")}
      </label>

      {withoutOrder && (
        <section aria-labelledby="no-order" className="receive">
          <h2 id="no-order" className="h-small">{t("goodsIn.start.noOrderTitle")}</h2>
          <Field label={t("goodsIn.supplier")}>
            {(p) => (
              <select {...p} disabled={unsure !== null} value={supplier} onChange={(e) => setSupplier(e.target.value)}>
                <option value="">{t("goodsIn.start.chooseSupplier")}</option>
                {suppliers.data?.filter((s) => s.active).map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
              </select>
            )}
          </Field>
          <button type="button" className="btn" disabled={supplier === "" || blocked(supplier, null)} onClick={() => start.mutate({ supplier_id: supplier, order_id: null })}>
            {t("goodsIn.start.noOrder")}
          </button>
        </section>
      )}
      {another && (
        <ConfirmDialog
          title={t("goodsIn.start.another")}
          message={t("goodsIn.start.anotherText")}
          confirm={t("goodsIn.start.another")}
          onConfirm={() => receive(another)}
          onClose={() => setAnother(null)}
        />
      )}
    </section>
  );
}
