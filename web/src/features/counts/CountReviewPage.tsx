import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { ApiError, apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { StackTable } from "../../components/StackTable";
import { apiErrorText } from "../../lib/errors";
import { isUnknownOutcome } from "../../lib/outcome";
import { timeoutSignal } from "../../lib/timeoutSignal";
import { useScansRefused } from "../../lib/useScansRefused";
import { ALWAYS, read, READ_MS, WRITE_MS } from "../goods-in/receiptData";
import { useWords } from "../goods-in/words";
import { countKey, LIST, refreshCount, reviewPartKey, URL } from "./countData";
import { ReviewTable, Totals } from "./ReviewTable";
import { Reopen, useCancel } from "./steps";
import { TakeOutDialog } from "./TakeOutDialog";
import { COUNT, type Count, type ReviewLine, type ReviewPage, type SetAsidePage, type SetToZero, type UncountedPage } from "./types";

const paged = <P extends { next_cursor: string | null }>(count: Count, part: string) => ({
  queryKey: reviewPartKey(count.id, count.version, part),
  initialPageParam: null as string | null,
  queryFn: ({ pageParam }: { pageParam: string | null }) => read<P>(`${URL}/${count.id}/${part}${pageParam ? `?cursor=${encodeURIComponent(pageParam)}` : ""}`),
  getNextPageParam: (last: P) => last.next_cursor,
  staleTime: 0,
  ...ALWAYS,
});

/** What was found beside what was expected; the manager decides, and posts it. */
export function CountReviewPage({ count, onSentBack }: {
  count: Count;
  /** The count is open again, so this page ends: whoever shows it says so. */
  onSentBack: (what: string) => void;
}) {
  const { t } = useTranslation();
  const { can } = useAuth();
  const words = useWords();
  const client = useQueryClient();
  const scanned = useScansRefused();
  const mayCount = can(COUNT);
  const review = useInfiniteQuery(paged<ReviewPage>(count, "review"));
  const uncounted = useInfiniteQuery(paged<UncountedPage>(count, "uncounted"));
  const aside = useInfiniteQuery(paged<SetAsidePage>(count, "set-aside"));
  const lines = review.data?.pages.flatMap((p) => p.items) ?? [];
  const totals = review.data?.pages[0].totals ?? null;
  const left = uncounted.data?.pages[0];
  const byHand = aside.data?.pages[0].count ?? 0;

  const [again, setAgain] = useState<ReadonlyMap<string, ReviewLine>>(new Map());
  const [takingOut, setTakingOut] = useState<ReviewLine | null>(null);
  const [asking, setAsking] = useState<"zero" | "post" | "again" | "cancel" | null>(null);
  const [said, setSaid] = useState("");
  const [showLeft, setShowLeft] = useState(false);
  /** The count was another one than the one shown here: it is read again, and said so. */
  const [changed, setChanged] = useState(false);
  const note = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    if (changed || said) note.current?.focus();
  }, [changed, said]);

  const failed = (e: unknown) => {
    setSaid("");
    setChanged(e instanceof ApiError && e.code === "count_changed");
    void refreshCount(client, count.id); // also after no answer: it may be done
  };
  const done = (now: Count) => {
    setChanged(false);
    client.setQueryData(countKey(count.id), now);
    void client.invalidateQueries({ queryKey: LIST });
  };
  const send = <T,>(action: string, json: unknown, ms = READ_MS) => apiFetch<T>(`${URL}/${count.id}/${action}`, { method: "POST", json, signal: timeoutSignal(ms) });
  const zero = useMutation({
    ...ALWAYS,
    mutationFn: () => send<SetToZero>("set-to-zero", { version: count.version }, WRITE_MS),
    onSuccess: (r) => {
      done(r.count);
      setSaid([t("counts.zeroDone", { count: r.products }), ...(r.set_aside > 0 ? [t("counts.zeroLeft", { count: r.set_aside })] : [])].join(" "));
    },
    onError: failed,
  });
  const post = useMutation({
    ...ALWAYS,
    mutationFn: () => send<Count>("post", { version: count.version }, WRITE_MS),
    onSuccess: (now) => {
      done(now);
      void client.invalidateQueries({ queryKey: ["stock"] });
    },
    onError: failed,
  });
  const namesOf = (products: readonly ReviewLine[]) => products.map((l) => words.name(l)).join(", ");
  const recount = useMutation({
    ...ALWAYS,
    mutationFn: (products: readonly ReviewLine[]) => send<Count>("send-back", { version: count.version, product_ids: products.map((p) => p.product_id) }, WRITE_MS),
    onSuccess: (now, products) => {
      done(now);
      onSentBack(t("counts.sentBack", { names: namesOf(products) }));
      void refreshCount(client, count.id);
    },
    onError: async (e, products) => {
      failed(e);
      if (!isUnknownOutcome(e)) return;
      await client.refetchQueries({ queryKey: countKey(count.id) });
      // It is done after all, or someone opened the count.
      if (client.getQueryData<Count>(countKey(count.id))?.status === "open") onSentBack(t("counts.sentBackMaybe", { names: namesOf(products) }));
    },
  });
  const cancel = useCancel(count.id);
  const busy = zero.isPending || post.isPending || recount.isPending || cancel.isPending;
  const error = zero.error ?? post.error ?? recount.error ?? cancel.error;
  const reset = () => {
    for (const m of [zero, post, recount, cancel]) m.reset();
    setChanged(false);
    setSaid("");
  };
  /** Nothing is decided on figures that are being read again. */
  const ready = review.isSuccess && uncounted.isSuccess && aside.isSuccess && !review.isRefetching && !uncounted.isRefetching;
  const stockOf = (page: UncountedPage) =>
    [...(page.pieces > 0 || page.grams === 0 ? [words.amount(page.pieces, "each")] : []), ...(page.grams > 0 ? [words.amount(page.grams, "weight")] : [])].join(t("counts.and"));

  const postText = () => {
    if (!totals || !left) return "";
    const value = totals.missing_minor === null ? "" : t("counts.postValue", { missing: words.apart(words.money(totals.missing_minor)), extra: words.apart(words.money(totals.surplus_minor ?? 0)) });
    const open = left.count + byHand;
    return [
      totals.different === 0 ? t("counts.postNone") : "",
      totals.different === 0 ? "" : value,
      open > 0 ? t("counts.postUncounted", { count: open }) : "",
      t("counts.postFinal"),
    ].filter(Boolean).join(" ");
  };
  const failure = (part: { isError: boolean; error: unknown; refetch: () => unknown }) =>
    part.isError && <p role="alert" className="form-error">{apiErrorText(part.error)} <button type="button" className="btn" onClick={() => void part.refetch()}>{t("orders.tryAgain")}</button></p>;
  const more = (part: { hasNextPage: boolean; isFetchingNextPage: boolean; fetchNextPage: () => unknown }) =>
    part.hasNextPage && <p className="center-note"><button type="button" className="btn" disabled={part.isFetchingNextPage} onClick={() => void part.fetchNextPage()}>{t("app.loadMore")}</button></p>;

  return (
    <>
      {scanned && <p role="status" className="banner banner--warning">{t("counts.scanned")}</p>}
      <div role="status">
        {changed && <p ref={note} tabIndex={-1} className="banner banner--warning">{t("counts.changed")}</p>}
        {!changed && said && <p ref={note} tabIndex={-1} className="banner banner--done">{said}</p>}
      </div>
      {error && !changed && !busy && <p role="alert" className="form-error">{isUnknownOutcome(error) ? t("counts.noAnswer") : apiErrorText(error)}</p>}

      <h2 className="h-small">{t("counts.differences")}</h2>
      <p className="form-note">{t("counts.expectedHint")}</p>
      {totals && <Totals totals={totals} />}
      {failure(review)}
      {review.isPending && <p role="status" className="center-note">{t("app.loading")}</p>}
      {review.isSuccess && lines.length === 0 && <p>{t("counts.nothingCounted")}</p>}
      {lines.length > 0 && (
        <ReviewTable
          lines={lines}
          actions={(line) => {
            const name = words.name(line);
            const marked = again.has(line.product_id);
            return (
              <div className="row-actions">
                  <label className="check">
                    <input
                      type="checkbox"
                      checked={marked}
                      disabled={busy}
                      aria-label={t("counts.againNamed", { name })}
                      onChange={() => {
                        const next = new Map(again);
                        if (marked) next.delete(line.product_id);
                        else next.set(line.product_id, line);
                        setAgain(next);
                      }}
                    />{" "}
                    {t("counts.again")}
                  </label>
                <button type="button" className="btn" disabled={busy} aria-label={t("counts.takeOutNamed", { name })} onClick={() => { reset(); setTakingOut(line); }}>{t("counts.takeOut")}</button>
              </div>
            );
          }}
        />
      )}
      {more(review)}
      {again.size > 0 && (
        <p className="count-again"><button type="button" className="btn btn--primary btn--tall" disabled={busy} onClick={() => { reset(); setAsking("again"); }}>{t("counts.sendBack", { count: again.size })}</button></p>
      )}

      {(count.scope !== "scanned" || byHand > 0) && (
        <section aria-labelledby="uncounted" className="receive__part">
          <h2 id="uncounted">{t("counts.uncounted")}</h2>
          {failure(uncounted)}
          {left && count.scope !== "scanned" && (left.count === 0 ? <p>✓ {t("counts.noneUncounted")}</p> : (
            <>
              <p>{t("counts.uncountedText", { count: left.count, stock: stockOf(left) })}</p>
              <div className="row-actions">
                <button type="button" className="btn" aria-expanded={showLeft} onClick={() => setShowLeft(!showLeft)}>{t(showLeft ? "counts.hideThem" : "counts.showThem")}</button>
                <button type="button" className="btn" disabled={busy || !ready} onClick={() => { reset(); setAsking("zero"); }}>{t("counts.zero")}</button>
              </div>
              {showLeft && (
                <>
                  <StackTable
                    columns={[{ label: t("goodsIn.product") }, { label: t("counts.inStock"), num: true }, ...(can("costs.view") ? [{ label: t("counts.value"), num: true }] : [])]}
                    rows={uncounted.data!.pages.flatMap((p) => p.items).map((p) => ({
                      key: p.product_id,
                      cells: [
                        <><strong dir="auto">{words.name(p)}</strong><small className="line-note"><bdi dir="ltr">{p.sku}</bdi></small></>,
                        words.amount(p.quantity, p.unit_type),
                        ...(can("costs.view") ? [p.value_minor === null ? null : <bdi>{words.money(p.value_minor)}</bdi>] : []),
                      ],
                    }))}
                  />
                  {more(uncounted)}
                </>
              )}
            </>
          ))}
          {failure(aside)}
          {byHand > 0 && (
            <>
              <h3>{t("counts.byHand", { count: byHand })}</h3>
              <p className="form-note">{t("counts.byHandHint")}</p>
              <StackTable
                columns={[{ label: t("goodsIn.product") }, { label: t("counts.inStock"), num: true }, { label: t("counts.whyColumn") }]}
                rows={aside.data!.pages.flatMap((p) => p.items).map((p) => ({
                  key: p.product_id,
                  cells: [
                    <><strong dir="auto">{words.name(p)}</strong><small className="line-note"><bdi dir="ltr">{p.sku}</bdi></small></>,
                    words.amount(p.quantity, p.unit_type),
                    t(`counts.why.${p.why}`, { number: words.document(p.other_count ?? "") }),
                  ],
                }))}
              />
              {more(aside)}
            </>
          )}
        </section>
      )}

      <div className="toolbar">
        <button type="button" className="btn btn--primary btn--tall" disabled={busy || !ready || (totals?.products ?? 0) === 0} onClick={() => { reset(); setAsking("post"); }}>{t(post.isPending ? "counts.posting" : "counts.post")}</button>
        {mayCount && <Reopen id={count.id} />}
        {mayCount && <button type="button" className="btn" disabled={busy} onClick={() => { reset(); setAsking("cancel"); }}>{t("counts.cancel")}</button>}
      </div>
      {post.isPending && <p role="status" className="form-note">{t("counts.postingHint")}</p>}

      {takingOut && (
        <TakeOutDialog
          countId={count.id}
          product={{ id: takingOut.product_id, name: takingOut.name }}
          onDone={() => {
            setSaid(t("counts.takenOut", { name: words.name(takingOut) }));
            setTakingOut(null);
          }}
          onClose={() => setTakingOut(null)}
        />
      )}
      {asking === "again" && (
        <ConfirmDialog
          title={t("counts.sendBack", { count: again.size })}
          message={t("counts.sendBackText", { names: namesOf([...again.values()]) })}
          confirm={t("counts.sendBackYes")}
          onConfirm={() => recount.mutate([...again.values()])}
          onClose={() => setAsking(null)}
        />
      )}
      {asking === "zero" && left && (
        <ConfirmDialog
          title={t("counts.zeroTitle", { count: left.count })}
          message={[t("counts.zeroText", { count: left.count, stock: stockOf(left) }), ...(byHand > 0 ? [t("counts.zeroLeaves", { count: byHand })] : []), t("counts.zeroWhen")].join(" ")}
          confirm={t("counts.zero")}
          onConfirm={() => zero.mutate()}
          onClose={() => setAsking(null)}
        />
      )}
      {asking === "post" && (
        <ConfirmDialog title={totals && totals.different > 0 ? t("counts.postTitle", { count: totals.different }) : t("counts.postNoneTitle")} message={postText()} confirm={t("counts.post")} onConfirm={() => post.mutate()} onClose={() => setAsking(null)} />
      )}
      {asking === "cancel" && (
        <ConfirmDialog title={t("counts.cancel")} message={t("counts.cancelText")} confirm={t("counts.cancel")} onConfirm={() => cancel.mutate()} onClose={() => setAsking(null)} />
      )}
    </>
  );
}
