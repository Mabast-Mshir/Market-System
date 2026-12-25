import { useInfiniteQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { Link, useSearchParams } from "react-router-dom";
import { useAuth } from "../../app/auth";
import { Field } from "../../components/Field";
import { StackTable } from "../../components/StackTable";
import { apiErrorText } from "../../lib/errors";
import { ALWAYS, read } from "../goods-in/receiptData";
import { useWords } from "../goods-in/words";
import { COUNTS } from "../stock/StockPage";
import { CountBadge, useScopeText } from "./CountBadge";
import { LIST, URL } from "./countData";
import { COUNT, COUNT_STATUSES, POST, type CountPageOut, type CountStatus } from "./types";

/** Stock counts, the newest first. */
export function CountListPage() {
  const { t } = useTranslation();
  const { can } = useAuth();
  const words = useWords();
  const scopeText = useScopeText();
  const [params, setParams] = useSearchParams();
  const status = COUNT_STATUSES.find((s) => s === params.get("status")) ?? "";
  const query = useInfiniteQuery({
    queryKey: [...LIST, status],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => {
      const search = new URLSearchParams({ limit: "50" });
      if (status) search.set("status", status);
      if (pageParam) search.set("cursor", pageParam);
      return read<CountPageOut>(`${URL}?${search}`);
    },
    getNextPageParam: (last) => last.next_cursor,
    staleTime: 0,
    ...ALWAYS,
  });
  const items = query.data?.pages.flatMap((p) => p.items) ?? [];
  /** What this user would do there. */
  const action = (s: CountStatus) => (s === "open" && can(COUNT) ? "continue" : s === "review" && can(POST) ? "review" : "open");

  return (
    <section aria-labelledby="counts-title">
      <div className="toolbar">
        <h1 id="counts-title">{t("counts.title")}</h1>
        {can(COUNT) && <Link className="btn btn--primary" to={`${COUNTS}/new`}>{t("counts.new")}</Link>}
      </div>
      <div className="toolbar">
        <Field label={t("goodsIn.status")}>
          {(p) => (
            <select {...p} value={status} onChange={(e) => setParams(e.target.value ? { status: e.target.value } : {}, { replace: true })}>
              <option value="">{t("goodsIn.anyStatus")}</option>
              {COUNT_STATUSES.map((s) => <option key={s} value={s}>{t(`counts.statuses.${s}`)}</option>)}
            </select>
          )}
        </Field>
      </div>
      {query.isError && <p role="alert" className="form-error">{apiErrorText(query.error)} <button type="button" className="btn" onClick={() => void query.refetch()}>{t("orders.tryAgain")}</button></p>}
      {query.isPending && <p role="status" className="center-note">{t("app.loading")}</p>}
      {query.isSuccess && items.length === 0 && <p className="center-note">{t(status ? "counts.noneFound" : "counts.none")}</p>}
      {items.length > 0 && (
        <StackTable
          columns={[
            { label: t("goodsIn.number") },
            { label: t("counts.of") },
            { label: t("goodsIn.status") },
            { label: t("goodsIn.started") },
            { label: t("counts.postedBy") },
            { label: t("app.actions"), hidden: true },
          ]}
          rows={items.map((c) => ({
            key: c.id,
            cells: [
              <bdi dir="ltr" className="whole">{c.number}</bdi>,
              <strong>{scopeText(c)}</strong>,
              <CountBadge status={c.status} />,
              words.by(c.created_by_name, c.created_at),
              c.posted_at ? words.by(c.posted_by_name, c.posted_at) : null,
              <Link className={action(c.status) === "open" ? "btn" : "btn btn--primary"} to={`${COUNTS}/${c.id}`} aria-label={t(`counts.actionNamed.${action(c.status)}`, { number: c.number })}>
                {t(`counts.action.${action(c.status)}`)}
              </Link>,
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
