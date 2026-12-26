import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { ApiError, apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { alreadyRecorded } from "../../lib/alreadyRecorded";
import { apiErrorText } from "../../lib/errors";
import { useFocusInvalid } from "../../lib/focus";
import { formatDateTime } from "../../lib/format";
import { isUnknownOutcome } from "../../lib/outcome";
import { useFormKeys } from "../../lib/requestKeys";
import { useMounted } from "../../lib/useMounted";
import { displayName } from "../products/types";
import { displayQuantity } from "../stock/display";
import { parseBaseUnits } from "../stock/quantity";
import { orderKeys, sendKeyed } from "./orderKeys";
import { reasonText } from "./reason";
import { MAX_PACKS, type OrderMade, type SuggestedSupplier, type Suggestion, type SuggestionPage, type Suggestions } from "./types";
import { timeoutSignal } from "../../lib/timeoutSignal";
import { ALWAYS, WRITE_MS } from "../goods-in/receiptData";

const PAGE = 200;
/** With more suppliers than this only the first is open: each open one loads its products. */
const OPEN_ALL = 3;

/** The products of one supplier, or (null) those without one. */
function useSuggested(supplierId: string | null, enabled: boolean) {
  return useInfiniteQuery({
    queryKey: ["suggestions", "products", supplierId],
    enabled,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => {
      const params = new URLSearchParams({ limit: String(PAGE) });
      if (supplierId) params.set("supplier_id", supplierId);
      if (pageParam) params.set("cursor", pageParam);
      return apiFetch<SuggestionPage>(`/api/purchase-suggestions/products?${params}`);
    },
    getNextPageParam: (last) => last.next_cursor,
  });
}

function MoreButton({ query }: { query: ReturnType<typeof useSuggested> }) {
  const { t } = useTranslation();
  if (!query.hasNextPage) return null;
  return (
    <button type="button" className="btn" disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>
      {t("app.loadMore")}
    </button>
  );
}

/** What the user changed on a suggestion. A tick holds only while the product's being on a draft
 *  does: one that came onto a draft since is not ordered twice by an old tick. */
type Edit = { packs?: string; tick?: { on: boolean; drafted: boolean } };
/** Lines that were sent without an answer: perhaps ordered, and then off the list. */
type Unsure = { product_id: string; name: string; packs: number }[];

function SupplierSection({ supplier, startOpen, onOrdered, refresh }: {
  supplier: SuggestedSupplier;
  startOpen: boolean;
  /** Lines were ordered, or perhaps: the section stays although its products may leave the list. */
  onOrdered: () => void;
  refresh: { run: () => void; busy: boolean };
}) {
  const { t, i18n } = useTranslation();
  const store = useAuth().me!.store;
  const lang = i18n.resolvedLanguage ?? "en";
  const queryClient = useQueryClient();
  const keys = useFormKeys(orderKeys);
  const id = useId();
  const [open, setOpen] = useState(startOpen);
  const [edits, setEdits] = useState<ReadonlyMap<string, Edit>>(new Map());
  const [invalid, setInvalid] = useState<object | null>(null);
  const [unsure, setUnsure] = useState<Unsure | null>(null);
  const body = useRef<HTMLDivElement>(null);
  const outcome = useRef<HTMLParagraphElement>(null);
  useFocusInvalid(body, invalid);
  const query = useSuggested(supplier.supplier_id, open);
  const items = query.data?.pages.flatMap((p) => p.items) ?? [];

  const waiting = new Set(unsure?.map((ln) => ln.product_id));
  const rows = items.filter((s) => !waiting.has(s.product_id)).map((s) => {
    const edit = edits.get(s.product_id);
    const drafted = s.drafts.length > 0;
    const text = edit?.packs ?? String(s.packs ?? "");
    const packs = parseBaseUnits(text, "each");
    return {
      s,
      drafted,
      name: displayName(s.name, store.default_locale),
      on: edit?.tick && edit.tick.drafted === drafted ? edit.tick.on : !drafted,
      text,
      packs: packs !== null && packs >= 1 && packs <= MAX_PACKS ? packs : null,
    };
  });
  const chosen = rows.filter((r) => r.on);
  const change = (productId: string, edit: Edit) => {
    if (order.isError) order.reset();
    setEdits((all) => new Map(all).set(productId, { ...all.get(productId), ...edit }));
  };

  const order = useMutation({
    ...ALWAYS,
    mutationFn: async (lines: { product_id: string; packs: number }[]) =>
      sendKeyed(keys, JSON.stringify([store.id, "suggested", supplier.supplier_id, lines]), (idempotency_key) =>
        apiFetch<OrderMade>(`/api/purchase-suggestions/${supplier.supplier_id}/order`, { method: "POST", json: { lines, idempotency_key }, signal: timeoutSignal(WRITE_MS) })),
    onSuccess: (_, lines) => {
      onOrdered();
      setUnsure(null);
      setEdits((all) => new Map([...all].filter(([product]) => !lines.some((ln) => ln.product_id === product))));
      void queryClient.invalidateQueries({ queryKey: ["orders"] });
    },
    onError: (e, lines) => {
      if (isUnknownOutcome(e)) {
        onOrdered();
        setUnsure(lines.map((ln) => ({ ...ln, name: names.current.get(ln.product_id) ?? "" })));
        // Turned away at the door (signed out, say), a second try tells nothing about the first.
      } else if (!(e instanceof ApiError && (e.status === 401 || e.status === 403))) setUnsure(null);
    },
    // Ordered or refused, the list may be another one now.
    onSettled: () => queryClient.invalidateQueries({ queryKey: ["suggestions"] }),
  });
  useEffect(() => {
    if (order.data) outcome.current?.focus(); // the ordered lines and perhaps the button are gone
  }, [order.data]);

  /** The names behind a refusal, as they were on the list when it was sent. */
  const names = useRef(new Map<string, string>());
  function submit() {
    if (order.isPending) return;
    if (chosen.some((r) => r.packs === null)) return setInvalid({});
    setInvalid(null);
    names.current = new Map(rows.map((r) => [r.s.product_id, r.name]));
    order.mutate(chosen.map((r) => ({ product_id: r.s.product_id, packs: r.packs! })));
  }
  const details = (order.error instanceof ApiError ? order.error.details : null) as { product_ids?: string[]; product_id?: string } | null;
  const about = [...(details?.product_ids ?? []), ...(details?.product_id ? [details.product_id] : [])]
    .map((p) => names.current.get(p)).filter((n) => n !== undefined);
  const outdated = order.error instanceof ApiError && order.error.code === "suggestion_outdated";

  const amount = (s: Suggestion, n: number) =>
    s.unit_type === "weight" ? displayQuantity(n, "weight", lang) : t("orders.pieces", { count: n, amount: displayQuantity(n, "each", lang) });

  return (
    <section className="card suggestion-card" aria-labelledby={`${id}-title`}>
      <h2 id={`${id}-title`}>
        <button type="button" className="disclosure" aria-expanded={open} aria-controls={`${id}-body`} onClick={() => setOpen(!open)}>
          <span><bdi>{supplier.name}</bdi></span>
          <small>{t("suggestions.products", { count: supplier.products })}</small>
        </button>
      </h2>
      <div id={`${id}-body`} ref={body} hidden={!open}>
        {query.isError && <p role="alert" className="form-error">{apiErrorText(query.error)}</p>}
        {open && query.isPending && <p role="status" className="form-note">{t("app.loading")}</p>}
        <ul className="suggestions">
          {rows.map(({ s, name, on, text, packs }) => (
            <li key={s.product_id}>
              <label className="check">
                <input type="checkbox" checked={on} onChange={(e) => change(s.product_id, { tick: { on: e.target.checked, drafted: s.drafts.length > 0 } })} />
                <span><strong dir="auto">{name}</strong> <bdi dir="ltr">{s.sku}</bdi></span>
              </label>
              <p className="suggestions__reason">{reasonText(s, t, lang)}</p>
              {s.drafts.length > 0 && (
                <p className="suggestions__draft">
                  {t("suggestions.onDraft")}{" "}
                  {s.drafts.map((d, i) => (
                    <span key={d.id}>{i > 0 && " · "}<Link to={`/orders/${d.id}`} className="row-link" dir="ltr">{d.number}</Link></span>
                  ))}
                </p>
              )}
              <div className="suggestions__packs">
                <label htmlFor={`${id}-${s.product_id}`}>{t("orders.packs")}<span className="sr-only">: {name}</span></label>
                <input
                  id={`${id}-${s.product_id}`}
                  className="cell-input"
                  dir="ltr"
                  inputMode="numeric"
                  autoComplete="off"
                  aria-invalid={invalid && on && packs === null ? true : undefined}
                  value={text}
                  onFocus={(e) => e.target.select()}
                  onChange={(e) => change(s.product_id, { packs: e.target.value })}
                />
                <span aria-live="polite">
                  {packs !== null && s.pack_size !== null &&
                    t("suggestions.makes", { size: amount(s, s.pack_size), amount: amount(s, packs * s.pack_size) })}
                </span>
              </div>
              {invalid && on && packs === null && <p className="field__error">{t("orders.packsInvalid")}</p>}
              {s.capped && <p className="line-note--warn">{t("suggestions.capped")}</p>}
            </li>
          ))}
        </ul>
        {query.hasNextPage && (
          <p className="form-note">{t("suggestions.shown", { shown: rows.length, all: supplier.products })} <MoreButton query={query} /></p>
        )}
        {order.isError && (
          <div role="alert" className="form-error">
            <p>{about.length > 0 && <><bdi>{about.join(t("suggestions.reason.and"))}</bdi>: </>}{apiErrorText(order.error)}</p>
            {outdated && <p><button type="button" className="btn" disabled={refresh.busy} onClick={refresh.run}>{t("suggestions.refresh")}</button></p>}
          </div>
        )}
        {unsure && (
          <div className="next-step">
            <p>{t("suggestions.maybe")}</p>
            <ul>
              {unsure.map((ln) => <li key={ln.product_id}>{t("suggestions.unsureLine", { name: ln.name, count: ln.packs })}</li>)}
            </ul>
            <button
              type="button"
              className="btn btn--primary"
              disabled={order.isPending}
              onClick={() => order.mutate(unsure.map(({ product_id, packs }) => ({ product_id, packs })))}
            >
              {t("suggestions.sendAgain")}
            </button>
          </div>
        )}
        <OrderedNote made={order.data} timezone={store.timezone} focus={outcome} />
        {rows.length > 0 && !unsure && (
          <button type="button" className="btn btn--primary" disabled={chosen.length === 0 || order.isPending} onClick={submit}>
            {t("suggestions.create", { count: chosen.length })}
          </button>
        )}
      </div>
    </section>
  );
}

function OrderedNote({ made, timezone, focus }: { made: OrderMade | undefined; timezone: string; focus: React.RefObject<HTMLParagraphElement | null> }) {
  const { t } = useTranslation();
  if (!made) return null;
  return (
    <p ref={focus} tabIndex={-1} role="status" className="banner">
      {made.replayed_at ? alreadyRecorded(made.replayed_at, timezone) : t("suggestions.created")}{" "}
      <Link to={`/orders/${made.id}`} className="row-link" dir="ltr">{made.number}</Link>
    </p>
  );
}

function WithoutSupplier({ count }: { count: number }) {
  const { t, i18n } = useTranslation();
  const { me, can } = useAuth();
  const lang = i18n.resolvedLanguage ?? "en";
  const query = useSuggested(null, true);
  const items = query.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <section className="card suggestion-card" aria-labelledby="no-supplier">
      <h2 id="no-supplier">{t("suggestions.withoutSupplier")} <small>{t("suggestions.products", { count })}</small></h2>
      <p className="form-note">{t("suggestions.withoutSupplierText")}</p>
      {query.isError && <p role="alert" className="form-error">{apiErrorText(query.error)}</p>}
      <ul className="suggestions">
        {items.map((s) => (
          <li key={s.product_id}>
            <p><strong dir="auto">{displayName(s.name, me!.store.default_locale)}</strong> <bdi dir="ltr">{s.sku}</bdi></p>
            <p className="suggestions__reason">{reasonText(s, t, lang)}</p>
            {can("catalogue.view") && (
              <Link to={`/products/${s.product_id}`} className="row-link">
                {t("suggestions.setSupplier")}<span className="sr-only">: {displayName(s.name, me!.store.default_locale)}</span>
              </Link>
            )}
          </li>
        ))}
      </ul>
      <MoreButton query={query} />
    </section>
  );
}

/** What to order, by supplier. An order made here is a draft: it is looked over and sent on its own page. */
export function SuggestionsPage() {
  const { t, i18n } = useTranslation();
  const store = useAuth().me!.store;
  const queryClient = useQueryClient();
  const mounted = useMounted();
  const query = useQuery({ queryKey: ["suggestions", "groups"], queryFn: () => apiFetch<Suggestions>("/api/purchase-suggestions") });
  const refresh = useMutation({
    ...ALWAYS,
    mutationFn: () => apiFetch<Suggestions>("/api/purchase-suggestions/refresh", { method: "POST", signal: timeoutSignal(WRITE_MS) }),
    onSuccess: (now) => {
      if (mounted.current) queryClient.setQueryData(["suggestions", "groups"], now);
      return queryClient.invalidateQueries({ queryKey: ["suggestions", "products"] });
    },
  });
  // A supplier whose last product was ordered stays, with the link to that order, until the page is left.
  const [ordered, setOrdered] = useState<SuggestedSupplier[]>([]);
  const data = query.data;
  const listed = new Set(data?.suppliers.map((s) => s.supplier_id));
  const shown = data
    ? [...data.suppliers, ...ordered.filter((s) => !listed.has(s.supplier_id))].sort((a, b) => (a.code < b.code ? -1 : 1))
    : [];
  const nothing = data && data.suppliers.length === 0 && data.without_supplier === 0;

  return (
    <section aria-labelledby="suggestions-title">
      <div className="toolbar">
        <h1 id="suggestions-title">{t("suggestions.title")}</h1>
        <button type="button" className="btn" disabled={refresh.isPending} onClick={() => refresh.mutate()}>
          {t(refresh.isPending ? "suggestions.refreshing" : "suggestions.refresh")}
        </button>
      </div>
      {data && (
        <p className="form-note" role="status">
          {data.suggested_at
            ? t("suggestions.at", { time: formatDateTime(data.suggested_at, i18n.resolvedLanguage ?? "en", store.timezone) })
            : t("suggestions.never")}
        </p>
      )}
      {refresh.isError && <p role="alert" className="form-error">{apiErrorText(refresh.error)}</p>}
      {query.isError && <p role="alert" className="form-error">{apiErrorText(query.error)}</p>}
      {query.isPending && <p role="status" className="center-note">{t("app.loading")}</p>}
      {nothing && data.suggested_at && shown.length === 0 && <p className="center-note">{t("suggestions.nothing")}</p>}
      {shown.map((s, i) => (
        <SupplierSection
          key={s.supplier_id}
          supplier={s}
          startOpen={i === 0 || shown.length <= OPEN_ALL}
          onOrdered={() => setOrdered((all) => [...all.filter((x) => x.supplier_id !== s.supplier_id), { ...s, products: 0 }])}
          refresh={{ run: () => refresh.mutate(), busy: refresh.isPending }}
        />
      ))}
      {data && data.without_supplier > 0 && <WithoutSupplier count={data.without_supplier} />}
    </section>
  );
}
