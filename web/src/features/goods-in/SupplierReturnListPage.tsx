import { useInfiniteQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { Link, useSearchParams } from "react-router-dom";
import { apiFetch } from "../../api/client";
import type { components } from "../../api/schema";
import { useAuth } from "../../app/auth";
import { Field } from "../../components/Field";
import { StackTable } from "../../components/StackTable";
import { apiErrorText } from "../../lib/errors";
import { useAllSuppliers } from "../suppliers/useAllSuppliers";
import { ReturnBadge } from "./ReturnBadge";
import { useWords } from "./words";

export function SupplierReturnListPage() {
  const { t } = useTranslation();
  const costs = useAuth().can("costs.view");
  const words = useWords();
  const [params, setParams] = useSearchParams();
  const supplier = params.get("supplier") ?? "";
  const suppliers = useAllSuppliers();
  const query = useInfiniteQuery({
    queryKey: ["supplier-returns", "list", supplier],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => {
      const search = new URLSearchParams({ limit: "50" });
      if (supplier) search.set("supplier_id", supplier);
      if (pageParam) search.set("cursor", pageParam);
      return apiFetch<components["schemas"]["SupplierReturnPage"]>(`/api/supplier-returns?${search}`);
    },
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = query.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <section aria-labelledby="returns-title">
      <div className="toolbar">
        <h1 id="returns-title">{t("supplierReturns.title")}</h1>
        <Link className="btn btn--primary" to="/supplier-returns/new">{t("supplierReturns.new")}</Link>
      </div>
      <div className="toolbar">
        <Field label={t("supplierReturns.supplier")}>
          {(p) => (
            <select {...p} value={supplier} onChange={(e) => setParams(e.target.value ? { supplier: e.target.value } : {}, { replace: true })}>
              <option value="">{t("orders.anySupplier")}</option>
              {suppliers.data?.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
            </select>
          )}
        </Field>
      </div>
      {query.isError && <p role="alert" className="form-error">{apiErrorText(query.error)}</p>}
      {query.isPending && <p role="status" className="center-note">{t("app.loading")}</p>}
      {query.isSuccess && items.length === 0 && <p className="center-note">{t(supplier ? "supplierReturns.noneFound" : "supplierReturns.none")}</p>}
      {items.length > 0 && (
        <StackTable
          columns={[
            { label: t("supplierReturns.number") },
            { label: t("supplierReturns.supplier") },
            { label: t("supplierReturns.status") },
            { label: t("supplierReturns.date") },
            { label: t("supplierReturns.lines"), num: true },
            { label: t("supplierReturns.creditNote") },
            ...(costs ? [{ label: t("supplierReturns.expectedCredit"), num: true }] : []),
          ]}
          rows={items.map((r) => ({
            key: r.id,
            cells: [
              <Link to={`/supplier-returns/${r.id}`} className="row-link" dir="ltr">{r.number}</Link>,
              <bdi>{r.supplier_name}</bdi>,
              <ReturnBadge status={r.status} />,
              words.when(r.posted_at),
              r.line_count,
              r.credit_note_number ? <bdi>{r.credit_note_number}</bdi> : "—",
              ...(costs ? [r.expected_credit_minor === null ? "—" : words.money(r.expected_credit_minor)] : []),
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
