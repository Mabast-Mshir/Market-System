import { useInfiniteQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { apiErrorText } from "../../lib/errors";
import { formatDateTime, formatMoney } from "../../lib/format";
import { displayName } from "../products/types";
import { promotionText } from "./promotionText";
import type { PromotionPage } from "./types";

const STATUSES = ["upcoming", "active", "ended", "cancelled"] as const;

export function PromotionListPage() {
  const { t, i18n } = useTranslation();
  const store = useAuth().me!.store;
  const [status, setStatus] = useState("");
  const query = useInfiniteQuery({
    queryKey: ["promotions", "list", status],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => {
      const params = new URLSearchParams({ ...(status ? { status } : {}), ...(pageParam ? { cursor: pageParam } : {}) });
      return apiFetch<PromotionPage>(`/api/promotions${params.size ? `?${params}` : ""}`);
    },
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = query.data?.pages.flatMap((p) => p.items) ?? [];
  const money = (minor: number) => formatMoney(minor, store.currency_exponent, store.currency_code, i18n.language);
  const when = (iso: string) => formatDateTime(iso, i18n.language, store.timezone);

  return (
    <section aria-labelledby="promotions-title">
      <div className="toolbar">
        <h1 id="promotions-title">{t("promotions.title")}</h1>
        <Link className="btn btn--primary" to="/promotions/new">{t("promotions.new")}</Link>
      </div>
      <div className="toolbar">
        <div className="field">
          <label htmlFor="promotion-status">{t("promotions.status.label")}</label>
          <select id="promotion-status" value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="">{t("promotions.status.all")}</option>
            {STATUSES.map((s) => (
              <option key={s} value={s}>{t(`promotions.status.${s}`)}</option>
            ))}
          </select>
        </div>
      </div>

      {query.isError && <p role="alert" className="form-error">{apiErrorText(query.error)}</p>}
      <div className="table-scroll">
        <table className="table">
          <thead>
            <tr>
              <th>{t("promotions.col.name")}</th>
              <th>{t("promotions.col.offer")}</th>
              <th>{t("promotions.col.starts")}</th>
              <th>{t("promotions.col.ends")}</th>
              <th>{t("promotions.status.label")}</th>
            </tr>
          </thead>
          <tbody>
            {items.map((p) => (
              <tr key={p.id}>
                <td>
                  <Link to={`/promotions/${p.id}`} dir="auto">{displayName(p.name, store.default_locale)}</Link>
                  {p.members_only && <> <span className="badge">{t("promotions.membersOnly")}</span></>}
                </td>
                <td dir="auto">{promotionText(p.summary, t, money)}</td>
                <td>{when(p.starts_at)}</td>
                <td>{when(p.ends_at)}</td>
                <td>{t(`promotions.status.${p.status}`)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {query.isPending && <p className="center-note" role="status">{t("app.loading")}</p>}
      {query.isSuccess && items.length === 0 && <p className="center-note">{t("promotions.empty")}</p>}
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
