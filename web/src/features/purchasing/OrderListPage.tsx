import { useInfiniteQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { Link, useSearchParams } from "react-router-dom";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { Field } from "../../components/Field";
import { StackTable } from "../../components/StackTable";
import { apiErrorText } from "../../lib/errors";
import { formatDateTime, formatDay, formatMoney } from "../../lib/format";
import { useAllSuppliers } from "../suppliers/useAllSuppliers";
import { StatusBadge } from "./StatusBadge";
import { STATUSES, type OrderPageOut, type OrderStatus } from "./types";

/** Purchase orders, the newest first. The filters are in the address, so Back returns to them. */
export function OrderListPage() {
  const { t, i18n } = useTranslation();
  const { me, can } = useAuth();
  const store = me!.store;
  const lang = i18n.resolvedLanguage ?? "en";
  const costs = can("costs.view");
  const [params, setParams] = useSearchParams();
  const status = STATUSES.find((s) => s === params.get("status")) ?? "";
  const supplier = params.get("supplier") ?? "";
  const suppliers = useAllSuppliers();

  const query = useInfiniteQuery({
    queryKey: ["orders", "list", status, supplier],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => {
      const search = new URLSearchParams({ limit: "50" });
      if (status) search.set("status", status);
      if (supplier) search.set("supplier_id", supplier);
      if (pageParam) search.set("cursor", pageParam);
      return apiFetch<OrderPageOut>(`/api/purchase-orders?${search}`);
    },
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = query.data?.pages.flatMap((p) => p.items) ?? [];

  function filter(name: "status" | "supplier", value: OrderStatus | string) {
    const next = new URLSearchParams(params);
    if (value) next.set(name, value);
    else next.delete(name);
    setParams(next, { replace: true });
  }

  return (
    <section aria-labelledby="orders-title">
      <div className="toolbar">
        <h1 id="orders-title">{t("orders.title")}</h1>
        {can("purchase_orders.manage") && <Link className="btn btn--primary" to="/orders/new">{t("orders.new")}</Link>}
      </div>
      <div className="toolbar">
        <Field label={t("orders.status")}>
          {(p) => (
            <select {...p} value={status} onChange={(e) => filter("status", e.target.value)}>
              <option value="">{t("orders.anyStatus")}</option>
              {STATUSES.map((s) => <option key={s} value={s}>{t(`orders.statuses.${s}`)}</option>)}
            </select>
          )}
        </Field>
        <Field label={t("orders.supplier")}>
          {(p) => (
            <select {...p} value={supplier} onChange={(e) => filter("supplier", e.target.value)}>
              <option value="">{t("orders.anySupplier")}</option>
              {suppliers.data?.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
            </select>
          )}
        </Field>
      </div>
      {suppliers.isError && <p role="alert" className="form-error">{apiErrorText(suppliers.error)}</p>}
      {query.isError && <p role="alert" className="form-error">{apiErrorText(query.error)}</p>}
      {query.isPending && <p role="status" className="center-note">{t("app.loading")}</p>}
      {query.isSuccess && items.length === 0 && (
        <p className="center-note">{t(status || supplier ? "orders.noneFound" : "orders.none")}</p>
      )}
      {items.length > 0 && (
        <StackTable
          columns={[
            { label: t("orders.number") },
            { label: t("orders.supplier") },
            { label: t("orders.status") },
            { label: t("orders.created") },
            { label: t("orders.expected") },
            { label: t("orders.products"), num: true },
            ...(costs ? [{ label: t("orders.total"), num: true }] : []),
          ]}
          rows={items.map((o) => ({
            key: o.id,
            cells: [
              <Link to={`/orders/${o.id}`} className="row-link" dir="ltr">{o.number}</Link>,
              <bdi>{o.supplier_name}</bdi>,
              <StatusBadge status={o.status} closedShort={o.closed_short} />,
              formatDateTime(o.created_at, lang, store.timezone),
              o.expected_date ? formatDay(o.expected_date, lang) : "—",
              o.line_count,
              ...(costs
                ? [o.total_cost_minor === null
                    ? t("orders.costMissing")
                    : formatMoney(o.total_cost_minor, store.currency_exponent, store.currency_code, lang)]
                : []),
            ],
          }))}
        />
      )}
      {query.hasNextPage && (
        <p className="center-note">
          <button type="button" className="btn" disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>
            {t("app.loadMore")}
          </button>
        </p>
      )}
    </section>
  );
}
