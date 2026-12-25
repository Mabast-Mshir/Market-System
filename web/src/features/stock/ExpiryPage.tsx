import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient, type InfiniteData } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { Field } from "../../components/Field";
import { useLeaveGuard } from "../../components/LeaveGuard";
import { alreadyRecorded } from "../../lib/alreadyRecorded";
import { apiErrorText } from "../../lib/errors";
import { timeoutSignal } from "../../lib/timeoutSignal";
import { forgetUnsavedWork, unsavedWork, useUnsavedWork } from "../../lib/unsavedWork";
import { useMounted } from "../../lib/useMounted";
import { useScansRefused } from "../../lib/useScansRefused";
import { useWords } from "../goods-in/words";
import { categoryLabel, type Category } from "../products/types";
import { EXPIRY, firstWindow, goodsKey, grouped, inDigits, inWords, isDated, longerWindow, WASTE, type Expiring, type ExpiringPage, type Goods, type Undated, type UndatedPage } from "./expiry";
import { printExpirySheet } from "./ExpirySheet";
import type { Adjustment } from "./stockAdjustKey";
import { ThrowAwayDialog } from "./ThrowAwayDialog";
import type { Recorded } from "./useAdjustment";
import { useExpiringCount } from "./useExpiringCount";

const READ_MS = 20_000;
const PRINT_PAGE = 200;

/** What was sent about goods on the list and never answered. */
type Unsure = { batch: Goods; sent: Adjustment };

const readPage = (days: number, category: string, cursor: string | null, limit?: number) => {
  const params = new URLSearchParams({
    days: String(days), ...(category ? { category_id: category } : {}), ...(cursor ? { cursor } : {}), ...(limit ? { limit: String(limit) } : {}),
  });
  return apiFetch<ExpiringPage>(`/api/stock/expiring?${params}`, { signal: timeoutSignal(READ_MS) });
};

const readUndated = (category: string, cursor: string | null, limit = 50) => {
  const params = new URLSearchParams({ limit: String(limit), ...(category ? { category_id: category } : {}), ...(cursor ? { cursor } : {}) });
  return apiFetch<UndatedPage>(`/api/stock/expiring/undated?${params}`, { signal: timeoutSignal(READ_MS) });
};
async function every<T>(read: (cursor: string | null) => Promise<{ items: T[]; next_cursor: string | null }>): Promise<T[]> {
  const all: T[] = [];
  let cursor: string | null = null;
  do {
    const page: { items: T[]; next_cursor: string | null } = await read(cursor);
    all.push(...page.items);
    cursor = page.next_cursor;
  } while (cursor);
  return all;
}

/** The morning round: what is past its date, or soon will be, to reduce or to throw away. */
export function ExpiryPage() {
  const { t, i18n } = useTranslation();
  const { me, can } = useAuth();
  const store = me!.store;
  const lang = i18n.resolvedLanguage ?? "en";
  const costs = can("costs.view");
  const words = useWords();
  const queryClient = useQueryClient();
  const mounted = useMounted();
  const scanned = useScansRefused();

  const alert = useExpiringCount();
  const [longer, setLonger] = useState<number | null>(null);
  const days = longer ?? firstWindow(alert.data?.days);
  const [category, setCategory] = useState("");
  const [kept] = useState(() => unsavedWork(me!.id, store.id, EXPIRY) as Unsure[] | null);
  const [unsure, setUnsure] = useState<readonly Unsure[]>(kept ?? []);
  useEffect(() => {
    if (kept) forgetUnsavedWork();
  }, [kept]);
  const [open, setOpen] = useState<{ batch: Goods; before: Adjustment | null } | null>(null);
  const [said, setSaid] = useState<string | null>(null);
  const message = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    if (said) message.current?.focus(); // the button that was pressed is gone with its batch
  }, [said]);

  const amountOf = ({ batch, sent }: Unsure) => words.amount(-sent.quantity_delta, batch.unit_type);
  const leaving = useLeaveGuard(unsure.length > 0, unsure.map((u) => t("expiry.maybe", { name: words.name(u.batch), quantity: amountOf(u) })).join(" "));
  useUnsavedWork(unsure.length > 0 ? { userId: me!.id, storeId: store.id, page: EXPIRY, value: unsure } : null);

  const list = useInfiniteQuery({
    queryKey: ["stock", "expiring", { days, category }],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => readPage(days, category, pageParam),
    getNextPageParam: (last) => last.next_cursor,
    enabled: !alert.isPending, // it says how far to look
    placeholderData: keepPreviousData,
    staleTime: 0,
    networkMode: "always",
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  const rest = useInfiniteQuery({
    queryKey: ["stock", "undated", category],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => readUndated(category, pageParam),
    getNextPageParam: (last) => last.next_cursor,
    placeholderData: keepPreviousData,
    staleTime: 0,
    networkMode: "always",
  });
  const undated = rest.data?.pages.flatMap((p) => p.items) ?? [];
  const categories = useQuery({
    queryKey: ["products", "categories"],
    queryFn: () => apiFetch<Category[]>("/api/categories"),
    enabled: can("catalogue.view"),
  });
  const byId = new Map((categories.data ?? []).map((c) => [c.id, c]));

  /** The whole list, also what is not loaded on the page: paper cannot load more. */
  const print = useMutation({
    networkMode: "always",
    mutationFn: async () => ({
      items: await every((cursor) => readPage(days, category, cursor, PRINT_PAGE)),
      undated: await every((cursor) => readUndated(category, cursor, PRINT_PAGE)),
    }),
    onSuccess: (all) => {
      const chosen = byId.get(category);
      if (mounted.current) printExpirySheet({ ...all, days, category: chosen ? categoryLabel(chosen, byId, store.default_locale) : null, store, now: new Date() });
    },
  });

  function recorded(batch: Goods, { replayed_at }: Recorded, body: Adjustment) {
    const what = t("expiry.done", { name: words.name(batch), quantity: words.amount(-body.quantity_delta, batch.unit_type) });
    setSaid(replayed_at ? `${what} ${alreadyRecorded(replayed_at, store.timezone)}` : what);
    setOpen(null);
    if (!isDated(batch) || batch.quantity_remaining + body.quantity_delta > 0) return; // the list is read again
    void queryClient.cancelQueries({ queryKey: ["stock", "expiring"] });
    queryClient.setQueriesData<InfiniteData<ExpiringPage>>({ queryKey: ["stock", "expiring"] }, (data) =>
      data && { ...data, pages: data.pages.map((p) => ({ ...p, items: p.items.filter((i) => i.batch_id !== batch.batch_id) })) });
  }
  const settled = (batch: Goods) => setUnsure((all) => all.filter((u) => goodsKey(u.batch) !== goodsKey(batch)));

  /** Stands where the batch's buttons were, or above the list if the batch is not on it any more. */
  const notice = (u: Unsure) => (
    <div key={goodsKey(u.batch)} role="alert" className="banner banner--warning banner__line expiry-unsure">
      <span>{t("expiry.maybe", { name: words.name(u.batch), quantity: amountOf(u) })}</span>
      <button type="button" className="btn" aria-label={t("expiry.sendAgainNamed", { name: words.name(u.batch) })} onClick={() => { setSaid(null); setOpen({ batch: u.batch, before: u.sent }); }}>{t("waste.sendAgain")}</button>
    </div>
  );
  const next = longerWindow(days);
  const row = (b: Expiring) => {
    const name = words.name(b);
    const date = words.day(b.expiry_date);
    const waiting = unsure.find((u) => goodsKey(u.batch) === goodsKey(b));
    return (
      <li key={b.batch_id} className="expiry-item">
        <div className="expiry-item__what">
          <strong dir="auto">{name}</strong> <span dir="ltr" className="whole">{b.sku}</span>
          <p>
            {Math.abs(b.days_left) > 1 || b.days_left < 0 ? <strong>{t(b.days_left < 0 ? "expiry.ago" : "expiry.in", { count: Math.abs(b.days_left) })} · </strong> : null}
            {inWords(b.expiry_date, lang)} · <bdi dir="ltr" className="whole">{inDigits(b.expiry_date)}</bdi>
          </p>
          <p>
            <strong>{t("expiry.left", { left: words.amount(b.quantity_remaining, b.unit_type) })}</strong>
            {b.lot_code && <> · {t("goodsIn.lot")} <bdi>{b.lot_code}</bdi></>}
            {costs && <> · <span className="whole">{b.value_minor === null ? t("expiry.valueUnknown") : t("expiry.value", { value: words.money(b.value_minor) })}</span></>}
          </p>
        </div>
        {waiting ? notice(waiting) : (
          <div className="expiry-item__actions">
            {b.days_left >= 0 && can("markdowns.create") && (
              <Link className="btn btn--tall" to="/labels/markdowns" state={{ batch: { ...b, value_minor: null } }} aria-label={t("expiry.reduceNamed", { name, date })}>{t("expiry.reduce")}</Link>
            )}
            {can("stock.record_waste") && (
              <button type="button" className="btn btn--tall" aria-label={t("expiry.throwAwayNamed", { name, date })} onClick={() => { setSaid(null); setOpen({ batch: b, before: null }); }}>
                {t("expiry.throwAway")}
              </button>
            )}
          </div>
        )}
      </li>
    );
  };

  const undatedRow = (u: Undated) => {
    const name = words.name(u);
    const waiting = unsure.find((w) => goodsKey(w.batch) === goodsKey(u));
    return (
      <li key={u.product_id} className="expiry-item">
        <div className="expiry-item__what">
          <strong dir="auto">{name}</strong> <span dir="ltr" className="whole">{u.sku}</span>
          <p><strong>{t("expiry.checkShelf")}</strong></p>
          <p>
            {u.quantity === null ? t("stock.beingCounted") : t("expiry.undatedAmount", { amount: words.amount(u.quantity, u.unit_type) })}
            {costs && u.quantity !== null && <> · <span className="whole">{u.value_minor === null ? t("expiry.valueUnknown") : t("expiry.value", { value: words.money(u.value_minor) })}</span></>}
          </p>
        </div>
        {waiting ? notice(waiting) : can("stock.record_waste") && (
          <div className="expiry-item__actions">
            <button type="button" className="btn btn--tall" aria-label={t("expiry.throwAwayNamed", { name, date: t("expiry.group.undated") })} onClick={() => { setSaid(null); setOpen({ batch: u, before: null }); }}>
              {t("expiry.throwAway")}
            </button>
          </div>
        )}
      </li>
    );
  };

  return (
    <section aria-labelledby="expiry-title">
      <h1 id="expiry-title">{t("expiry.title")}</h1>
      <div role="status">{scanned && (
        <p className="banner banner--warning">{t("expiry.scanned")} {can("stock.record_waste") && <Link to={WASTE} className="row-link">{t("nav.waste")}</Link>}</p>
      )}</div>
      {!list.isPending && unsure.filter((u) => ![...items, ...undated].some((i) => goodsKey(i) === goodsKey(u.batch))).map(notice)}
      <div role="status">{said && <p ref={message} tabIndex={-1} className="banner banner--done">{said}</p>}</div>

      <div className="toolbar">
        {can("catalogue.view") && (
          <Field label={t("labels.shelf.category")}>
            {(p) => (
              <select {...p} value={category} onChange={(e) => setCategory(e.target.value)}>
                <option value="">{t("labels.shelf.allCategories")}</option>
                {categories.data?.map((c) => <option key={c.id} value={c.id}>{categoryLabel(c, byId, lang)}</option>)}
              </select>
            )}
          </Field>
        )}
        <button type="button" className="btn" disabled={list.isFetching} onClick={() => void queryClient.invalidateQueries({ queryKey: ["stock"] })}>
          {t(list.isFetching ? "app.loading" : "expiry.refresh")}
        </button>
        <button type="button" className="btn" disabled={print.isPending || items.length + undated.length === 0} onClick={() => print.mutate()}>{t("expiry.print")}</button>
      </div>
      {print.isError && <p role="alert" className="form-error">{apiErrorText(print.error)}</p>}
      {list.isError && <p role="alert" className="form-error">{apiErrorText(list.error)} {items.length > 0 && t("expiry.old")}</p>}

      {grouped(items).map(({ group, items: batches }) => (
        <section key={group} aria-labelledby={`expiry-${group}`} className={`expiry-group expiry-group--${group}`}>
          <h2 id={`expiry-${group}`}>{t(`expiry.group.${group}`)}</h2>
          <ul className="expiry-list">{batches.map(row)}</ul>
        </section>
      ))}
      {list.isPending && <p className="center-note" role="status">{t("app.loading")}</p>}
      {list.isSuccess && items.length === 0 && <p>✓ {t("expiry.none")}</p>}
      {list.hasNextPage ? (
        <p><button type="button" className="btn" disabled={list.isFetching} onClick={() => void list.fetchNextPage()}>{t("app.loadMore")}</button></p>
      ) : list.isSuccess && (
        <div className="banner__line">
          <span>{t("expiry.shownDays", { count: days })}</span>
          {next !== undefined && <button type="button" className="btn" disabled={list.isPlaceholderData} onClick={() => setLonger(next)}>{t("expiry.more")}</button>}
        </div>
      )}

      {rest.isError && <p role="alert" className="form-error">{apiErrorText(rest.error)} <button type="button" className="btn" onClick={() => void rest.refetch()}>{t("orders.tryAgain")}</button></p>}
      {undated.length > 0 && (
        <section aria-labelledby="expiry-undated" className="expiry-group expiry-group--undated">
          <h2 id="expiry-undated">{t("expiry.group.undated")}</h2>
          <p className="form-note">{t("expiry.undatedWhy")}</p>
          <ul className="expiry-list">{undated.map(undatedRow)}</ul>
          {rest.hasNextPage && <p><button type="button" className="btn" disabled={rest.isFetchingNextPage} onClick={() => void rest.fetchNextPage()}>{t("expiry.moreUndated")}</button></p>}
        </section>
      )}

      {open && (
        <ThrowAwayDialog
          key={goodsKey(open.batch)}
          batch={open.batch}
          before={open.before}
          onRecorded={(made, body) => recorded(open.batch, made, body)}
          onSettled={() => settled(open.batch)}
          onUnsure={(sent) => setUnsure((all) => (all.some((u) => goodsKey(u.batch) === goodsKey(open.batch)) ? all : [...all, { batch: open.batch, sent }]))}
          onClose={() => setOpen(null)}
        />
      )}
      {leaving.question}
    </section>
  );
}
