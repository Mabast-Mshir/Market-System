import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useAuth } from "../../app/auth";
import { apiErrorText } from "../../lib/errors";
import { useMounted } from "../../lib/useMounted";
import { ALWAYS, read } from "../goods-in/receiptData";
import { useWords } from "../goods-in/words";
import { readAll, reviewPartKey, URL } from "./countData";
import { printCountSheet } from "./CountSheet";
import { ReviewTable, Totals } from "./ReviewTable";
import type { Count, ReviewLine, ReviewPage } from "./types";

/** The worker corrects the stock, a few products at a time. The page only looks on. */
export function PostingCount({ count }: { count: Count }) {
  const { t } = useTranslation();
  const words = useWords();
  const { done, total, failed } = count.progress ?? { done: 0, total: 0, failed: 0 };
  return (
    <section className="banner" aria-labelledby="posting">
      <h2 id="posting">{t("counts.posting")}</h2>
      <p role="status">{t("counts.progress", { done: words.number(done), total: words.number(total) })}</p>
      <progress className="count-progress" aria-labelledby="posting" max={Math.max(total, 1)} value={done} />
      {failed > 0 && <p>⚠ {t("counts.failedSoFar", { count: failed })}</p>}
      <p>{t("counts.mayLeave")}</p>
    </section>
  );
}

/** What a posted count found and did. It does not change any more. */
export function PostedCount({ count }: { count: Count }) {
  const { t } = useTranslation();
  const { me, can } = useAuth();
  const client = useQueryClient();
  const mounted = useMounted();
  const costs = can("costs.view");
  const [withValue, setWithValue] = useState(false);
  const [everything, setEverything] = useState(false);
  const failed = count.progress?.failed ?? 0;
  useEffect(() => {
    void client.invalidateQueries({ queryKey: ["stock"] }); // it was corrected while this was shown
  }, [client, count.id]);
  const path = `${URL}/${count.id}/review`;
  const review = useInfiniteQuery({
    queryKey: reviewPartKey(count.id, count.version, "posted"),
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => read<ReviewPage>(pageParam ? `${path}?cursor=${encodeURIComponent(pageParam)}` : path),
    getNextPageParam: (last) => last.next_cursor,
    ...ALWAYS,
  });
  const wrong = useQuery({ queryKey: reviewPartKey(count.id, count.version, "failed"), queryFn: () => readAll<ReviewLine>(`${path}?only_failed=true`), enabled: failed > 0, ...ALWAYS });
  const totals = review.data?.pages[0].totals ?? null;
  const lines = review.data?.pages.flatMap((p) => p.items) ?? [];
  /** The whole list, also what is not loaded on the page: paper cannot load more. */
  const print = useMutation({
    ...ALWAYS,
    // What agreed comes last.
    mutationFn: async () => (await readAll<ReviewLine>(path, undefined, (last) => !everything && last?.difference === 0)).filter((l) => everything || l.difference !== 0),
    onSuccess: (all) => {
      if (mounted.current) printCountSheet({ count, lines: all, totals: totals!, withValue: costs && withValue, everything, store: me!.store, now: new Date() });
    },
  });

  return (
    <>
      {totals && (
        <p role="status" className={failed > 0 ? "banner banner--warning" : "banner banner--done"}>
          {failed > 0 ? "" : "✓ "}{t("counts.done", { count: totals.different - failed })} {failed > 0 && t("counts.doneFailed", { count: failed })}
        </p>
      )}
      {failed > 0 && (
        <section aria-labelledby="failed" className="receive__part">
          <h2 id="failed">{t("counts.failedTitle")}</h2>
          <p>{t("counts.failedHint")}</p>
          {wrong.isError && <p role="alert" className="form-error">{apiErrorText(wrong.error)}</p>}
          {wrong.data && <ReviewTable lines={wrong.data} />}
        </section>
      )}
      <section aria-labelledby="results" className="receive__part">
        <h2 id="results">{t("counts.results")}</h2>
        {totals && <Totals totals={totals} />}
        <fieldset className="plain count-print">
          <legend className="sr-only">{t("counts.print")}</legend>
          {costs && <label className="check"><input type="checkbox" checked={withValue} onChange={(e) => setWithValue(e.target.checked)} /> {t("counts.printValue")}</label>}
          <label className="check"><input type="checkbox" checked={everything} onChange={(e) => setEverything(e.target.checked)} /> {t("counts.printAll")}</label>
          <button type="button" className="btn" disabled={print.isPending || !totals} onClick={() => print.mutate()}>{t(print.isPending ? "app.loading" : "counts.print")}</button>
        </fieldset>
        {print.isError && <p role="alert" className="form-error">{apiErrorText(print.error)}</p>}
        {review.isError && <p role="alert" className="form-error">{apiErrorText(review.error)} <button type="button" className="btn" onClick={() => void review.refetch()}>{t("orders.tryAgain")}</button></p>}
        {review.isPending && <p role="status" className="center-note">{t("app.loading")}</p>}
        {lines.length > 0 && <ReviewTable lines={lines} />}
        {review.hasNextPage && <p className="center-note"><button type="button" className="btn" disabled={review.isFetchingNextPage} onClick={() => void review.fetchNextPage()}>{t("app.loadMore")}</button></p>}
      </section>
    </>
  );
}
