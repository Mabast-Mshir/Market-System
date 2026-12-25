import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { StackTable } from "../../components/StackTable";
import { alreadyRecorded } from "../../lib/alreadyRecorded";
import { apiErrorText } from "../../lib/errors";
import { formatDateTime, formatDay, formatMoney, formatQuantity } from "../../lib/format";
import { displayName, type UnitType } from "../products/types";
import { displayQuantity } from "../stock/display";
import { OrderActions } from "./OrderActions";
import { OrderEditor } from "./OrderEditor";
import { lineTotal } from "./orderForm";
import { SendDialog } from "./SendDialog";
import { StatusBadge } from "./StatusBadge";
import type { Order } from "./types";

/** An order as it stands: one that was sent, or any for someone who only receives goods. */
function OrderView({ order }: { order: Order }) {
  const { t, i18n } = useTranslation();
  const { me, can } = useAuth();
  const store = me!.store;
  const lang = i18n.resolvedLanguage ?? "en";
  const costs = can("costs.view");
  const money = (minor: number | null) =>
    minor === null ? t("orders.costMissing") : formatMoney(minor, store.currency_exponent, store.currency_code, lang);
  const when = (iso: string) => formatDateTime(iso, lang, store.timezone);
  const amount = (n: number, unit: UnitType) =>
    unit === "weight" ? displayQuantity(n, unit, lang) : t("orders.pieces", { count: n, amount: displayQuantity(n, unit, lang) });
  const open = order.status === "sent" || order.status === "partly_received";
  const facts: [string, string | null][] = [
    ["created", when(order.created_at)],
    ["sentAt", order.sent_at && when(order.sent_at)],
    ["expected", order.expected_date && formatDay(order.expected_date, lang)],
    ["closedAt", order.closed_at && when(order.closed_at)],
    ["cancelledAt", order.cancelled_at && when(order.cancelled_at)],
    ["notes", order.notes],
  ];
  return (
    <>
      <dl className="facts">
        {facts.map(([k, v]) => v && <div key={k}><dt>{t(`orders.${k}`)}</dt><dd dir="auto">{v}</dd></div>)}
      </dl>
      {order.lines.length === 0 && <p>{t("orders.empty")}</p>}
      {order.lines.length > 0 && (
        <StackTable
          columns={[
            { label: t("orders.product") },
            { label: t("orders.supplierSku") },
            { label: t("orders.packsBySize"), num: true },
            { label: t("orders.ordered"), num: true },
            ...(order.status === "draft" ? [] : [{ label: t("orders.received"), num: true }]),
            ...(costs ? [{ label: t("orders.packCost"), num: true }, { label: t("orders.lineTotal"), num: true }] : []),
          ]}
          rows={order.lines.map((ln) => {
            const missing = ln.quantity - ln.quantity_received;
            return {
              key: ln.id,
              cells: [
                <><strong dir="auto">{displayName(ln.name, store.default_locale)}</strong> <span dir="ltr">{ln.sku}</span></>,
                ln.supplier_sku ? <bdi dir="ltr">{ln.supplier_sku}</bdi> : "—",
                `${formatQuantity(ln.packs, "each", lang)} × ${amount(ln.pack_size, ln.unit_type)}`,
                amount(ln.quantity, ln.unit_type),
                ...(order.status === "draft"
                  ? []
                  : [
                      <>
                        {amount(ln.quantity_received, ln.unit_type)}
                        {missing > 0 && order.status !== "cancelled" && (
                          <small className="line-note">{t(open ? "orders.toCome" : "orders.neverCame", { amount: amount(missing, ln.unit_type) })}</small>
                        )}
                        {missing < 0 && <small className="line-note">{t("orders.over", { amount: amount(-missing, ln.unit_type) })}</small>}
                      </>,
                    ]),
                ...(costs ? [money(ln.pack_cost_minor), money(lineTotal({ packs: ln.packs, cost: ln.pack_cost_minor }))] : []),
              ],
            };
          })}
        />
      )}
      {costs && order.lines.length > 0 && (
        <p className="order-total">{t("orders.total")}: <strong>{money(order.total_cost_minor)}</strong></p>
      )}
    </>
  );
}

function StoredOrder({ id }: { id: string }) {
  const { t } = useTranslation();
  const { me, can } = useAuth();
  const store = me!.store;
  const manage = can("purchase_orders.manage");
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const location = useLocation();
  // How the user came here: said once, and not again when the page is loaded again.
  const [arrived] = useState(() => location.state as { made?: "created" | "copied"; replayedAt?: string | null } | null);
  useEffect(() => {
    if (arrived) void navigate(location.pathname, { replace: true, state: null });
  }, []);
  const [dirty, setDirty] = useState(false);
  const [sheet, setSheet] = useState(false);
  const title = useRef<HTMLHeadingElement>(null);

  const query = useQuery({
    queryKey: ["orders", "detail", id],
    queryFn: () => apiFetch<Order>(`/api/purchase-orders/${id}`),
  });
  const order = query.data;
  const onStored = useCallback((now: Order) => {
    setDirty(false);
    queryClient.setQueryData(["orders", "detail", now.id], now);
    void queryClient.invalidateQueries({ queryKey: ["orders", "list"] });
    void queryClient.invalidateQueries({ queryKey: ["suggestions"] });
  }, [queryClient]);

  // The buttons that moved the order on are gone: back to its heading, which says where it stands.
  const status = order?.status;
  const before = useRef(status);
  useEffect(() => {
    if (before.current !== undefined && before.current !== status) title.current?.focus();
    before.current = status;
  }, [status]);

  if (query.isError && !order) return <p role="alert" className="form-error">{apiErrorText(query.error)}</p>;
  if (!order) return <p role="status" className="center-note">{t("app.loading")}</p>;
  // What is typed stays on the page also when the order was sent or cancelled meanwhile.
  const editing = manage && (order.status === "draft" || dirty);
  return (
    <>
      <h1 ref={title} tabIndex={-1}>
        {t("orders.order")} <bdi dir="ltr">{order.number}</bdi> <StatusBadge status={order.status} closedShort={order.closed_short} />
      </h1>
      <p><Link to={`/suppliers/${order.supplier_id}`} className="row-link"><bdi>{order.supplier_name}</bdi></Link></p>
      {arrived?.made && (arrived.replayedAt || order.status === "draft") && (
        <p role="status" className="banner">
          {arrived.replayedAt ? alreadyRecorded(arrived.replayedAt, store.timezone) : t(`orders.${arrived.made}Note`)}
        </p>
      )}
      {order.status === "draft" && order.left_out.length > 0 && (
        <div className="banner banner--warning">
          {t("orders.leftOut")}
          <ul>
            {order.left_out.map((p) => (
              <li key={p.product_id}><bdi>{displayName(p.name, store.default_locale)}</bdi> · <bdi dir="ltr">{p.sku}</bdi></li>
            ))}
          </ul>
        </div>
      )}
      {editing ? (
        <OrderEditor order={order} onDirty={setDirty} onStored={onStored} />
      ) : (
        <>
          <OrderView order={order} />
          {manage && (order.status === "sent" || order.status === "partly_received") && (
            <p><button type="button" className="btn" onClick={() => setSheet(true)}>{t("orders.send.again")}</button></p>
          )}
          {manage && <OrderActions order={order} dirty={false} onChanged={onStored} />}
          {sheet && <SendDialog order={order} onClose={() => setSheet(false)} />}
        </>
      )}
    </>
  );
}

export function OrderPage() {
  const { t } = useTranslation();
  const { id } = useParams();
  return (
    <section>
      <p><Link to="/orders" className="row-link">{t("orders.back")}</Link></p>
      {id === undefined ? (
        <>
          <h1>{t("orders.new")}</h1>
          <OrderEditor key="new" order={null} onDirty={ignore} onStored={ignore} />
        </>
      ) : (
        <StoredOrder key={id} id={id} />
      )}
    </section>
  );
}
const ignore = () => {};
