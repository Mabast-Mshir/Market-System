import { useInfiniteQuery } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { StackTable } from "../../components/StackTable";
import { formatUnitCost } from "../../lib/cost";
import { apiErrorText } from "../../lib/errors";
import { formatMoney } from "../../lib/format";
import { displayQuantity } from "./display";
import { useDebounced } from "../../lib/useDebounced";
import { MovementsDrawer } from "./MovementsDrawer";
import type { Balance, BalancePage } from "./types";

const PAGE_SIZE = 50;
export const SEARCH_DEBOUNCE_MS = 250;

/** The list of stock counts; a new one is started below it, at `/new`. */
export const COUNTS = "/stock/counts";

/** `opens` tells whether a page exists for this user (app/menu.tsx). */
export function StockPage({ opens = () => false }: { opens?: (can: (permission: string) => boolean, to: string) => boolean }) {
  const { t, i18n } = useTranslation();
  const { me, can } = useAuth();
  const store = me!.store;
  const costs = can("costs.view");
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
  const money = (minor: number) => formatMoney(minor, store.currency_exponent, store.currency_code, lang);
  const perUnit = (price: string, unit: Balance["unit_type"]) => (unit === "weight" ? t("labels.print.perKg", { price }) : price);
  /** Only of the whole list, and only if every value in it is known. */
  function totalText(): string | null {
    if (!costs || !query.isSuccess || items.length < 2) return null;
    if (query.hasNextPage) return t("stock.totalWhenLoaded");
    const unknown = items.filter((b) => b.value_minor === null).length;
    if (unknown > 0) return t("stock.totalUnknown", { count: unknown });
    return t("stock.total", { count: items.length, value: money(items.reduce((sum, b) => sum + b.value_minor!, 0)) });
  }
  const total = totalText();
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
          <label className="check">
            <input type="checkbox" checked={negativeOnly} onChange={(e) => setNegativeOnly(e.target.checked)} />{" "}
            {t("stock.negativeOnly")}
          </label>
        </div>
      </div>

      {query.isError && <p role="alert" className="form-error">{apiErrorText(query.error)}</p>}
      {negativeOnly && items.length > 0 && can("stock_counts.count") && opens(can, COUNTS) && (
        <p><Link className="btn btn--primary" to={`${COUNTS}/new?scope=negative`}>{t("stock.countThese")}</Link></p>
      )}
      {items.length > 0 && (
        <StackTable
          columns={[
            { label: t("stock.col.sku") },
            { label: t("stock.col.name") },
            { label: t("stock.col.quantity"), num: true },
            ...(costs ? [{ label: t("stock.col.averageCost"), num: true }, { label: t("stock.col.value"), num: true }] : []),
          ]}
          rows={items.map((b) => ({
            key: b.product_id,
            cells: [
              <button type="button" className="btn btn--link" dir="ltr" onClick={(e) => {
                opener.current = e.currentTarget;
                setOpen(b);
              }}>{b.sku}</button>,
              <span dir="auto">{b.name}</span>,
              b.quantity === null ? t("stock.beingCounted") : (
                <bdi className={b.quantity < 0 ? "qty--negative" : undefined}>{displayQuantity(b.quantity, b.unit_type, lang)}</bdi>
              ),
              ...(costs ? [
                b.avg_cost_micro === null ? null : perUnit(formatUnitCost(b.avg_cost_micro, b.unit_type, store, lang), b.unit_type),
                b.value_minor === null ? null : money(b.value_minor),
              ] : []),
            ],
          }))}
        />
      )}
      {total && <p className="order-total">{total}</p>}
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
