import { useInfiniteQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { apiFetch } from "../../api/client";
import type { components } from "../../api/schema";
import { apiErrorText } from "../../lib/errors";

type Page = components["schemas"]["CustomerPageOut"];

/**
 * Member search. What is typed may be a phone number, e-mail or card code, so it is sent in a
 * POST body (never a URL), held only in this component and not cached once the page is left.
 */
export function CustomerListPage() {
  const { t } = useTranslation();
  const [text, setText] = useState("");
  const [q, setQ] = useState("");
  const query = useInfiniteQuery({
    queryKey: ["customers", "search", q],
    gcTime: 0,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) =>
      apiFetch<Page>("/api/customers/search", { method: "POST", json: { q: q || null, cursor: pageParam } }),
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = query.data?.pages.flatMap((p) => p.items) ?? [];

  function search(e: FormEvent) {
    e.preventDefault();
    setQ(text.trim());
  }

  return (
    <section aria-labelledby="customers-title">
      <h1 id="customers-title">{t("customers.title")}</h1>
      <form onSubmit={search} className="toolbar" role="search">
        <div className="field">
          <label htmlFor="customer-search">{t("customers.search")}</label>
          <input id="customer-search" type="search" dir="auto" autoComplete="off" value={text} onChange={(e) => setText(e.target.value)} />
        </div>
        <button type="submit" className="btn btn--primary">{t("customers.find")}</button>
      </form>
      {query.isError && <p role="alert" className="form-error">{apiErrorText(query.error)}</p>}
      <div className="table-scroll">
        <table className="table">
          <thead>
            <tr>
              <th>{t("customers.name")}</th>
              <th>{t("customers.phone")}</th>
              <th>{t("customers.email")}</th>
              <th>{t("customers.card")}</th>
            </tr>
          </thead>
          <tbody>
            {items.map((c) => (
              <tr key={c.id}>
                <td><Link to={`/customers/${c.id}`} dir="auto">{c.name ?? t("customers.noName")}</Link></td>
                <td>{c.phone && <bdi dir="ltr">{c.phone}</bdi>}</td>
                <td>{c.email && <bdi dir="ltr">{c.email}</bdi>}</td>
                <td>{c.card_code && <bdi dir="ltr">{c.card_code}</bdi>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {query.isPending && <p className="center-note" role="status">{t("app.loading")}</p>}
      {query.isSuccess && items.length === 0 && <p className="center-note">{t("customers.none")}</p>}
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
