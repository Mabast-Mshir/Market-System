import { useInfiniteQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { Link, useSearchParams } from "react-router-dom";
import { apiFetch } from "../../api/client";
import { Field } from "../../components/Field";
import { StackTable } from "../../components/StackTable";
import { apiErrorText } from "../../lib/errors";
import { useAllSuppliers } from "../suppliers/useAllSuppliers";
import { ReceiptBadge } from "./ReceiptBadge";
import { ALWAYS } from "./receiptData";
import { RECEIPT_STATUSES, type ReceiptPageOut } from "./types";
import { useWords } from "./words";

/** Deliveries: those being received first, so that anyone can go on with one, then the newest. */
export function GoodsInListPage() {
  const { t } = useTranslation();
  const words = useWords();
  const [params, setParams] = useSearchParams();
  const status = RECEIPT_STATUSES.find((s) => s === params.get("status")) ?? "";
  const supplier = params.get("supplier") ?? "";
  const suppliers = useAllSuppliers();
  const query = useInfiniteQuery({
    queryKey: ["goods-in", "list", status, supplier],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => {
      const search = new URLSearchParams({ limit: "50" });
      if (status) search.set("status", status);
      if (supplier) search.set("supplier_id", supplier);
      if (pageParam) search.set("cursor", pageParam);
      return apiFetch<ReceiptPageOut>(`/api/goods-in?${search}`);
    },
    getNextPageParam: (last) => last.next_cursor,
    staleTime: 0,
    ...ALWAYS,
  });
  const items = query.data?.pages.flatMap((p) => p.items) ?? [];
  function filter(name: "status" | "supplier", value: string) {
    const next = new URLSearchParams(params);
    if (value) next.set(name, value);
    else next.delete(name);
    setParams(next, { replace: true });
  }

  return (
    <section aria-labelledby="goods-in-title">
      <div className="toolbar">
        <h1 id="goods-in-title">{t("goodsIn.title")}</h1>
        <Link className="btn btn--primary" to="/goods-in/new">{t("goodsIn.new")}</Link>
      </div>
      <div className="toolbar">
        <Field label={t("goodsIn.status")}>
          {(p) => (
            <select {...p} value={status} onChange={(e) => filter("status", e.target.value)}>
              <option value="">{t("goodsIn.anyStatus")}</option>
              {RECEIPT_STATUSES.map((s) => <option key={s} value={s}>{t(`goodsIn.statuses.${s}`)}</option>)}
            </select>
          )}
        </Field>
        <Field label={t("goodsIn.supplier")}>
          {(p) => (
            <select {...p} value={supplier} onChange={(e) => filter("supplier", e.target.value)}>
              <option value="">{t("orders.anySupplier")}</option>
              {suppliers.data?.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
            </select>
          )}
        </Field>
      </div>
      {query.isError && <p role="alert" className="form-error">{apiErrorText(query.error)}</p>}
      {query.isPending && <p role="status" className="center-note">{t("app.loading")}</p>}
      {query.isSuccess && items.length === 0 && <p className="center-note">{t(status || supplier ? "goodsIn.noneFound" : "goodsIn.none")}</p>}
      {items.length > 0 && (
        <StackTable
          columns={[
            { label: t("goodsIn.supplier") },
            { label: t("goodsIn.number") },
            { label: t("goodsIn.order") },
            { label: t("goodsIn.status") },
            { label: t("goodsIn.started") },
            { label: t("goodsIn.lastEdited") },
            { label: t("goodsIn.products"), num: true },
            { label: t("app.actions"), hidden: true },
          ]}
          rows={items.map((r) => ({
            key: r.id,
            cells: [
              <strong dir="auto">{r.supplier_name}</strong>,
              r.number ? <Link to={`/goods-in/${r.id}`} className="row-link" dir="ltr">{r.number}</Link> : t("goodsIn.noNumber"),
              r.order_number ? <bdi dir="ltr">{r.order_number}</bdi> : t("goodsIn.noOrder"),
              <ReceiptBadge status={r.status} />,
              words.by(r.created_by_name, r.created_at),
              words.by(r.updated_by_name, r.updated_at),
              r.line_count,
              r.status === "draft" && (
                <Link className="btn btn--primary" to={`/goods-in/${r.id}`} aria-label={t("goodsIn.continueNamed", { name: [r.supplier_name, r.order_number].filter(Boolean).join(", ") })}>
                  {t("goodsIn.continue")}
                </Link>
              ),
            ],
          }))}
        />
      )}
      {query.hasNextPage && (
        <p className="center-note">
          <button type="button" className="btn" disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>{t("app.loadMore")}</button>
        </p>
      )}
    </section>
  );
}
