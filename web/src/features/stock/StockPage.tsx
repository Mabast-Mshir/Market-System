import { useInfiniteQuery } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch } from "../../api/client";
import { apiErrorText } from "../../lib/errors";
import { displayQuantity } from "./display";
import { useDebounced } from "../../lib/useDebounced";
import { MovementsDrawer } from "./MovementsDrawer";
import type { Balance, BalancePage } from "./types";

const PAGE_SIZE = 50;
export const SEARCH_DEBOUNCE_MS = 250;

export function StockPage() {
  const { t, i18n } = useTranslation();
  const lang = i18n.resolvedLanguage ?? "en";
  const [search, setSearch] = useState("");
  const [negativeOnly, setNegativeOnly] = useState(false);
  const [open, setOpen] = useState<Balance | null>(null);
  const opener = useRef<HTMLButtonElement | null>(null);
  const term = useDebounced(search.trim(), SEARCH_DEBOUNCE_MS);

  const query = useInfiniteQuery({
    queryKey: ["stock", "list", { term, negativeOnly }],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => {
      const params = new URLSearchParams({ limit: String(PAGE_SIZE) });
      if (term) params.set("search", term);
      if (negativeOnly) params.set("negative_only", "true");
      if (pageParam) params.set("cursor", pageParam);
      return apiFetch<BalancePage>(`/api/stock?${params}`);
    },
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = query.data?.pages.flatMap((p) => p.items) ?? [];
  // Keep the drawer showing the freshest balance after an adjustment.
  const current = open ? (items.find((i) => i.product_id === open.product_id) ?? open) : null;

  return (
    <section aria-labelledby="stock-title">
      <div className="toolbar">
        <h1 id="stock-title">{t("stock.title")}</h1>
      </div>
      <div className="toolbar">
        <div className="field toolbar__grow">
          <label htmlFor="stock-search">{t("stock.search")}</label>
          <input id="stock-search" type="search" dir="auto" value={search} onChange={(e) => setSearch(e.target.value)} />
        </div>
        <div className="field">
          <label>
            <input type="checkbox" checked={negativeOnly} onChange={(e) => setNegativeOnly(e.target.checked)} />{" "}
            {t("stock.negativeOnly")}
          </label>
        </div>
      </div>

      {query.isError && <p role="alert" className="form-error">{apiErrorText(query.error)}</p>}
      <table className="table">
        <thead>
          <tr>
            <th>{t("stock.col.sku")}</th>
            <th>{t("stock.col.name")}</th>
            <th className="num">{t("stock.col.quantity")}</th>
          </tr>
        </thead>
        <tbody>
          {items.map((b) => (
            <tr key={b.product_id}>
              <td>
                <button type="button" className="btn btn--link" dir="ltr" onClick={(e) => {
                    opener.current = e.currentTarget;
                    setOpen(b);
                  }}>{b.sku}</button>
              </td>
              <td dir="auto">{b.name}</td>
              <td className="num">
                {b.quantity === null ? (
                  t("stock.beingCounted")
                ) : (
                  <span dir="ltr" className={b.quantity < 0 ? "qty--negative" : undefined}>
                    {displayQuantity(b.quantity, b.unit_type, lang)}
                  </span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {query.isPending && <p className="center-note" role="status">{t("stock.loading")}</p>}
      {query.isSuccess && items.length === 0 && <p className="center-note">{t("stock.empty")}</p>}
      {query.hasNextPage && (
        <p className="center-note">
          <button type="button" className="btn" disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>
            {t("stock.loadMore")}
          </button>
        </p>
      )}
      {current && <MovementsDrawer key={current.product_id} product={current} onClose={() => {
        setOpen(null);
        opener.current?.focus();
      }} />}
    </section>
  );
}
