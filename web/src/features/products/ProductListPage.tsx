import { useInfiniteQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useNavigate } from "react-router-dom";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { formatMoney } from "../../lib/format";
import { apiErrorText } from "../../lib/errors";
import { displayName, type ProductPage } from "./types";

const PAGE_SIZE = 50;
export const SEARCH_DEBOUNCE_MS = 250;

function useDebounced<T>(value: T, ms: number): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const id = setTimeout(() => setDebounced(value), ms);
    return () => clearTimeout(id);
  }, [value, ms]);
  return debounced;
}

export function ProductListPage() {
  const { t, i18n } = useTranslation();
  const { me, can } = useAuth();
  const navigate = useNavigate();
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("");
  const term = useDebounced(search.trim(), SEARCH_DEBOUNCE_MS);

  const query = useInfiniteQuery({
    queryKey: ["products", "list", { term, status }],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => {
      const params = new URLSearchParams({ limit: String(PAGE_SIZE) });
      if (term) params.set("search", term);
      if (status) params.set("status", status);
      if (pageParam) params.set("after", pageParam);
      return apiFetch<ProductPage>(`/api/products?${params}`);
    },
    getNextPageParam: (last) => last.next_cursor,
  });

  const store = me!.store;
  const lang = i18n.resolvedLanguage ?? "en";
  const items = query.data?.pages.flatMap((p) => p.items) ?? [];

  return (
    <section aria-labelledby="products-title">
      <div className="toolbar">
        <h1 id="products-title">{t("products.list.title")}</h1>
        {can("catalogue.edit") && (
          <button type="button" className="btn btn--primary" onClick={() => navigate("/products/new")}>
            {t("products.list.new")}
          </button>
        )}
      </div>
      <div className="toolbar">
        <div className="field toolbar__grow">
          <label htmlFor="product-search">{t("products.list.search")}</label>
          <input
            id="product-search"
            type="search"
            dir="auto"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
        <div className="field">
          <label htmlFor="product-status">{t("products.list.statusFilter")}</label>
          <select id="product-status" value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="">{t("products.list.statusAll")}</option>
            <option value="active">{t("products.status.active")}</option>
            <option value="discontinued">{t("products.status.discontinued")}</option>
          </select>
        </div>
      </div>

      {query.isError && <p role="alert" className="form-error">{apiErrorText(query.error)}</p>}
      <table className="table">
        <thead>
          <tr>
            <th>{t("products.list.col.sku")}</th>
            <th>{t("products.list.col.name")}</th>
            <th>{t("products.list.col.barcode")}</th>
            <th>{t("products.list.col.unit")}</th>
            <th className="num">{t("products.list.col.price")}</th>
          </tr>
        </thead>
        <tbody>
          {items.map((p) => (
            <tr key={p.id}>
              <td>
                <Link to={`/products/${p.id}`} dir="ltr">{p.sku}</Link>
              </td>
              <td dir="auto">{displayName(p.name, store.default_locale)}</td>
              <td dir="ltr">{p.barcodes[0] ?? "—"}</td>
              <td>{t(`products.unit.${p.unit_type}`)}</td>
              <td className="num">
                {p.current_price_minor === null
                  ? "—"
                  : formatMoney(p.current_price_minor, store.currency_exponent, store.currency_code, lang)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {query.isPending && <p className="center-note" role="status">{t("products.list.loading")}</p>}
      {query.isSuccess && items.length === 0 && <p className="center-note">{t("products.list.empty")}</p>}
      {query.hasNextPage && (
        <p className="center-note">
          <button type="button" className="btn" disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>
            {query.isFetchingNextPage ? t("products.list.loading") : t("products.list.loadMore")}
          </button>
        </p>
      )}
    </section>
  );
}
