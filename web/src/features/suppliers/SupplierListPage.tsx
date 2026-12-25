import { useInfiniteQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { StackTable } from "../../components/StackTable";
import { apiErrorText } from "../../lib/errors";
import type { SupplierPageOut } from "./types";

export function SupplierListPage() {
  const { t } = useTranslation();
  const { can } = useAuth();
  const query = useInfiniteQuery({
    queryKey: ["suppliers", "list"],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => {
      const params = new URLSearchParams({ limit: "50" });
      if (pageParam) params.set("cursor", pageParam);
      return apiFetch<SupplierPageOut>(`/api/suppliers?${params}`);
    },
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = query.data?.pages.flatMap((p) => p.items) ?? [];

  return (
    <section aria-labelledby="suppliers-title">
      <div className="toolbar">
        <h1 id="suppliers-title">{t("suppliers.title")}</h1>
        {can("suppliers.manage") && <Link className="btn btn--primary" to="/suppliers/new">{t("suppliers.new")}</Link>}
      </div>
      {query.isError && <p role="alert" className="form-error">{apiErrorText(query.error)}</p>}
      {query.isPending && <p role="status" className="center-note">{t("app.loading")}</p>}
      {query.isSuccess && items.length === 0 && <p className="center-note">{t("suppliers.none")}</p>}
      {items.length > 0 && (
        <StackTable
          columns={[
            { label: t("suppliers.code") },
            { label: t("suppliers.name") },
            { label: t("suppliers.contactName") },
            { label: t("suppliers.phone") },
            { label: t("suppliers.leadTimeShort"), num: true },
          ]}
          rows={items.map((s) => ({
            key: s.id,
            cells: [
              <Link to={`/suppliers/${s.id}`} className="row-link" dir="ltr">{s.code}</Link>,
              <><bdi>{s.name}</bdi> {!s.active && <span className="badge badge--warn">{t("suppliers.inactive")}</span>}</>,
              s.contact_name === null ? "—" : <bdi>{s.contact_name}</bdi>,
              s.phone === null ? "—" : <span dir="ltr">{s.phone}</span>,
              s.lead_time_days,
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
