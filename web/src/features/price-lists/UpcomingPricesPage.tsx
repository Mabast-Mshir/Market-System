import { useInfiniteQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { apiFetch } from "../../api/client";
import type { components } from "../../api/schema";
import { useAuth } from "../../app/auth";
import { apiErrorText } from "../../lib/errors";
import { formatDateTime, formatMoney } from "../../lib/format";
import { storeLocalToIso } from "../reports/storeTime";

type Page = components["schemas"]["UpcomingPage"];

/** The server's own default window, used when only "From" is chosen. */
const WINDOW_DAYS = 30;

const addDays = (day: string, n: number) =>
  new Date(Date.parse(`${day}T00:00:00Z`) + n * 86_400_000).toISOString().slice(0, 10);

/** Prices that will start, from the store's midnight of "From" to the end of "To". */
export function UpcomingPricesPage() {
  const { t, i18n } = useTranslation();
  const store = useAuth().me!.store;
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const reversed = from !== "" && to !== "" && to < from;

  const midnight = (day: string) => storeLocalToIso(`${day}T00:00`, store.timezone);
  const start = from ? midnight(from) : null;
  const end = to ? midnight(addDays(to, 1)) : from ? midnight(addDays(from, WINDOW_DAYS)) : null;
  const range = { ...(start ? { from: start } : {}), ...(end ? { to: end } : {}) };

  const query = useInfiniteQuery({
    queryKey: ["products", "upcoming", start, end],
    enabled: !reversed,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => {
      const params = new URLSearchParams({ ...range, ...(pageParam ? { cursor: pageParam } : {}) });
      return apiFetch<Page>(`/api/prices/upcoming${params.size ? `?${params}` : ""}`);
    },
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = query.data?.pages.flatMap((p) => p.items) ?? [];
  const money = (minor: number) => formatMoney(minor, store.currency_exponent, store.currency_code, i18n.language);
  const when = (iso: string) => formatDateTime(iso, i18n.language, store.timezone);

  return (
    <section aria-labelledby="upcoming-title">
      <h1 id="upcoming-title">{t("upcoming.title")}</h1>
      <div className="toolbar">
        <div className="field">
          <label htmlFor="upcoming-from">{t("upcoming.from")}</label>
          <input id="upcoming-from" type="date" value={from} onChange={(e) => setFrom(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="upcoming-to">{t("upcoming.to")}</label>
          <input id="upcoming-to" type="date" value={to} onChange={(e) => setTo(e.target.value)} />
        </div>
      </div>
      <p className="form-note">{t("upcoming.hint")}</p>
      {reversed && <p role="alert" className="form-error">{t("upcoming.reversed")}</p>}
      {query.isError && <p role="alert" className="form-error">{apiErrorText(query.error)}</p>}
      <div className="table-scroll">
        <table className="table">
          <thead>
            <tr>
              <th>{t("priceLists.col.sku")}</th>
              <th>{t("upcoming.name")}</th>
              <th className="num">{t("priceLists.col.current")}</th>
              <th className="num">{t("priceLists.col.new")}</th>
              <th>{t("priceLists.col.from")}</th>
              <th>{t("priceLists.col.to")}</th>
              <th>{t("upcoming.setBy")}</th>
            </tr>
          </thead>
          <tbody>
            {items.map((p) => (
              <tr key={p.price_id}>
                <td><Link to={`/products/${p.product_id}`} dir="ltr">{p.sku}</Link></td>
                <td dir="auto">{p.name}</td>
                <td className="num">{p.current_minor === null ? "—" : money(p.current_minor)}</td>
                <td className="num">{money(p.new_minor)}</td>
                <td>{when(p.effective_from)}</td>
                <td>{p.effective_to ? when(p.effective_to) : "—"}</td>
                <td dir="auto">{p.created_by_username ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {query.isLoading && <p className="center-note" role="status">{t("app.loading")}</p>}
      {query.isSuccess && items.length === 0 && <p className="center-note">{t("upcoming.empty")}</p>}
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
