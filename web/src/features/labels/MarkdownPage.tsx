import { useInfiniteQuery, useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { ApiError, apiFetch } from "../../api/client";
import type { components } from "../../api/schema";
import { useAuth } from "../../app/auth";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { Field } from "../../components/Field";
import { useLeaveGuard } from "../../components/LeaveGuard";
import { StackTable } from "../../components/StackTable";
import { alreadyRecorded } from "../../lib/alreadyRecorded";
import { apiErrorText } from "../../lib/errors";
import { amountExample, formatDateTime, formatMoney, parseMoney, toAscii } from "../../lib/format";
import { isSettled, isUnknownOutcome } from "../../lib/outcome";
import { useFormKeys } from "../../lib/requestKeys";
import { timeoutSignal } from "../../lib/timeoutSignal";
import { forgetUnsavedWork, unsavedWork, useUnsavedWork } from "../../lib/unsavedWork";
import { useWords } from "../goods-in/words";
import { displayName, type Product } from "../products/types";
import { ProductPicker } from "../promotions/ProductPicker";
import { sendKeyed } from "../purchasing/orderKeys";
import { displayQuantity } from "../stock/display";
import { EXPIRY, inDigits, inWords, type Expiring } from "../stock/expiry";
import { parseKgToGrams } from "../till/weight";
import type { Markdown, MarkdownPageData, StickerPrint } from "./api";
import { markdownKeys } from "./markdownKeys";
import { printStickers } from "./MarkdownStickers";
import { useMounted } from "../../lib/useMounted";

type MarkdownIn = Omit<components["schemas"]["MarkdownIn"], "idempotency_key">;
type Made = components["schemas"]["MarkdownMadeOut"];

/** The server's limit of stickers for one markdown. */
const MAX_STICKERS = 200;
const key = ["markdowns"] as const;
/** Making 200 stickers takes the server a moment. */
const CREATE_MS = 30_000;
/** What a batch holds, and how much of that has a sticker already (batch_short). */
type Short = { remaining: number; on_stickers: number };

/** What a session that ended leaves behind while it is not known whether the stickers were made. */
type Kept = { unsure: MarkdownIn; product: Product | null; price: string; weight: string; useBy: string; reason: string; count: string };

/** `batch`: the stickers are for these goods, chosen on the expiry list. */
function MarkdownForm({ batch, onLeaveBatch, onStart, onCreated }: {
  batch: Expiring | null;
  onLeaveBatch: () => void;
  onStart: () => void;
  onCreated: (md: Made) => void;
}) {
  const { t, i18n } = useTranslation();
  const { me } = useAuth();
  const store = me!.store;
  const queryClient = useQueryClient();
  const words = useWords();
  const page = `markdowns:${batch?.batch_id ?? ""}`;
  const [kept] = useState(() => unsavedWork(me!.id, store.id, page) as Kept | null);
  useEffect(() => {
    if (kept) forgetUnsavedWork();
  }, [kept]);
  const [picked, setProduct] = useState<Product | null>(kept?.product ?? null);
  const known = useQuery({
    queryKey: ["products", "detail", batch?.product_id],
    queryFn: () => apiFetch<Product>(`/api/products/${batch!.product_id}`),
    enabled: batch !== null,
  });
  const product = batch ? (known.data ?? null) : picked;
  const [price, setPrice] = useState(kept?.price ?? "");
  const [weight, setWeight] = useState(kept?.weight ?? "");
  const [useBy, setUseBy] = useState(kept?.useBy ?? "");
  const [reason, setReason] = useState(kept?.reason ?? (batch ? t("labels.markdown.shortDate") : ""));
  // Of weighed goods the number depends on the weight of each.
  const [count, setCount] = useState(kept?.count ?? (batch?.unit_type === "each" ? String(Math.min(batch.quantity_remaining, MAX_STICKERS)) : "1"));
  const [showErrors, setShowErrors] = useState(false);

  const keys = useFormKeys(markdownKeys);
  /** Sent, and never answered: until it is, exactly this is sent again and nothing can be changed. */
  const [unsure, setUnsure] = useState<MarkdownIn | null>(kept?.unsure ?? null);
  const leaving = useLeaveGuard(unsure !== null, t("labels.markdown.maybe"));
  useUnsavedWork(unsure ? { userId: me!.id, storeId: store.id, page, value: { unsure, product: picked, price, weight, useBy, reason, count } satisfies Kept } : null);
  const create = useMutation({
    mutationFn: (body: MarkdownIn) =>
      sendKeyed(keys, JSON.stringify([store.id, body]), (idempotency_key) =>
        apiFetch<Made>("/api/markdowns", { method: "POST", json: { ...body, idempotency_key }, signal: timeoutSignal(CREATE_MS) })),
    networkMode: "always",
    onSuccess: (md) => {
      setUnsure(null);
      setProduct(null);
      setPrice("");
      setWeight("");
      setUseBy("");
      setReason("");
      setCount("1");
      setShowErrors(false);
      onCreated(md);
    },
    onError: (e, body) => {
      if (isUnknownOutcome(e)) setUnsure(body);
      else if (isSettled(e)) setUnsure(null);
      if (e instanceof ApiError && e.code === "batch_short") {
        const { remaining, on_stickers } = e.details as Short;
        const room = roomFor({ remaining, on_stickers }) || roomFor({ remaining, on_stickers: 0 });
        if (room > 0 && stickers > room) setCount(String(room));
      }
    },
    onSettled: () => void queryClient.invalidateQueries({ queryKey: key }),
  });
  const short = create.error instanceof ApiError && create.error.code === "batch_short" ? (create.error.details as Short) : null;

  const weighed = product?.unit_type === "weight";
  const grams = weighed ? parseKgToGrams(weight) : null;
  /** How many stickers the goods of the batch are still enough for. */
  function roomFor({ remaining, on_stickers }: Short): number {
    const left = remaining - on_stickers;
    return Math.min(MAX_STICKERS, weighed ? (grams ? Math.floor(left / grams) : MAX_STICKERS) : left);
  }
  // With no room at all the server is asked again: stickers may have been cancelled meanwhile.
  const limit = short && roomFor(short) > 0 ? short : { remaining: short?.remaining || (batch?.quantity_remaining ?? 0), on_stickers: 0 };
  const most = batch ? roomFor(limit) : MAX_STICKERS;
  const number = toAscii(count.trim());
  const stickers = /^[0-9]+$/.test(number) ? Number(number) : 0;
  const errors = {
    price: parseMoney(price, store.currency_exponent) === null
      ? t("checkout.amountInvalid", { example: amountExample(store.currency_exponent) })
      : undefined,
    weight: weighed && grams === null ? t("labels.markdown.weightInvalid") : undefined,
    reason: reason.trim() === "" ? t("labels.markdown.required") : undefined,
    count: stickers >= 1 && stickers <= most ? undefined
      : batch && most < 1 ? t("labels.markdown.tooHeavy", { left: words.amount(batch.quantity_remaining, batch.unit_type) })
      : batch ? t("labels.markdown.countMost", { count: most }) : t("labels.markdown.countInvalid"),
  };
  const shown: Partial<typeof errors> = showErrors ? errors : {};

  function failure(e: unknown): string {
    if (short && batch) {
      const { remaining, on_stickers } = short;
      const amount = (n: number) => displayQuantity(n, batch.unit_type, i18n.language);
      if (remaining === 0) return t("expiry.nothingLeft");
      if (on_stickers >= remaining) return t("labels.markdown.allHave", { of: amount(remaining) });
      return `${t("labels.markdown.onStickers", { on: amount(on_stickers), of: amount(remaining) })} ${t("labels.markdown.stillFree", { left: amount(remaining - on_stickers) })}`;
    }
    return e instanceof ApiError && e.code === "already_expired" ? t("labels.markdown.pastDate") : apiErrorText(e);
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    if (unsure) return create.mutate(unsure);
    setShowErrors(true);
    if (!product || Object.values(errors).some(Boolean)) return;
    onStart();
    create.mutate({
      product_id: product.id,
      price: toAscii(price.trim()),
      quantity_grams: grams,
      ...(batch ? { batch_id: batch.batch_id } : { use_by: useBy || null }),
      reason: reason.trim(),
      label_count: stickers,
    });
  }

  return (
    <form className="panel" onSubmit={submit} noValidate aria-label={t("labels.markdown.title")}>
      <fieldset className="plain" disabled={unsure !== null || create.isPending}>
      {product ? (
        <>
          <p>
            <strong dir="auto">{displayName(product.name, i18n.language)}</strong> · <span dir="ltr">{product.sku}</span>
          </p>
          <p className="form-note">
            {product.current_price_minor === null
              ? t("labels.markdown.noPrice")
              : t("labels.markdown.current", {
                  price: t(weighed ? "labels.print.perKg" : "labels.print.each", {
                    price: formatMoney(product.current_price_minor, store.currency_exponent, store.currency_code, i18n.language),
                  }),
                })}
          </p>
          <p><button type="button" className="btn" onClick={() => (batch ? onLeaveBatch() : setProduct(null))}>{t("labels.markdown.change")}</button></p>
        </>
      ) : batch ? (
        known.isError
          ? <p role="alert" className="form-error">{apiErrorText(known.error)} <button type="button" className="btn" onClick={() => void known.refetch()}>{t("orders.tryAgain")}</button></p>
          : <p role="status">{t("app.loading")}</p>
      ) : (
        <ProductPicker label={t("labels.markdown.product")} onPick={(p) => { create.reset(); setProduct(p); }} />
      )}
      <Field label={t("labels.markdown.price")} hint={t("labels.markdown.priceHint")} error={shown.price}>
        {(p) => <input {...p} dir="ltr" inputMode="decimal" value={price} onChange={(e) => setPrice(e.target.value)} />}
      </Field>
      {weighed && (
        <Field label={t("labels.markdown.weight")} error={shown.weight}>
          {(p) => <input {...p} dir="ltr" inputMode="decimal" value={weight} onChange={(e) => setWeight(e.target.value)} />}
        </Field>
      )}
      {batch ? (
        <dl className="facts">
          <div><dt>{t("labels.markdown.useByColumn")}</dt><dd>{inWords(batch.expiry_date, i18n.language)} · <bdi dir="ltr">{inDigits(batch.expiry_date)}</bdi></dd></div>
          {batch.lot_code && <div><dt>{t("goodsIn.lot")}</dt><dd><bdi>{batch.lot_code}</bdi></dd></div>}
          <div><dt>{t("labels.markdown.left")}</dt><dd>{words.amount(batch.quantity_remaining, batch.unit_type)}</dd></div>
        </dl>
      ) : (
        <Field label={t("labels.markdown.useBy")}>
          {(p) => <input {...p} type="date" value={useBy} onChange={(e) => setUseBy(e.target.value)} />}
        </Field>
      )}
      <Field label={t("labels.markdown.reason")} error={shown.reason}>
        {(p) => <input {...p} dir="auto" maxLength={200} value={reason} onChange={(e) => setReason(e.target.value)} />}
      </Field>
      <Field label={t("labels.markdown.count")} hint={batch && most > 0 && !(short && limit !== short) && (!weighed || grams) ? t("labels.markdown.countMost", { count: most }) : undefined} error={shown.count}>
        {(p) => <input {...p} dir="ltr" inputMode="numeric" value={count} onChange={(e) => setCount(e.target.value)} />}
      </Field>
      </fieldset>
      {!create.isPending && (unsure || create.isError) && <p role="alert" className="form-error">{unsure ? t("labels.markdown.maybe") : failure(create.error)}</p>}
      <button type="submit" className="btn btn--primary" disabled={!product || create.isPending}>
        {t(create.isPending ? "labels.markdown.creating" : unsure ? "waste.sendAgain" : "labels.markdown.create")}
      </button>
      {leaving.question}
    </form>
  );
}

/** Reduced-price stickers: create and print them, reprint the unsold ones, or cancel them. */
export function MarkdownPage() {
  const { t, i18n } = useTranslation();
  const store = useAuth().me!.store;
  const qc = useQueryClient();
  const words = useWords();
  const navigate = useNavigate();
  // The expiry list sends its batch along; a reload keeps it.
  const { state, pathname } = useLocation();
  const batch = (state as { batch?: Expiring } | null)?.batch ?? null;
  const [fromList, setFromList] = useState(false);
  if (batch && !fromList) setFromList(true); // the way back stays when the stickers are made
  const mounted = useMounted();
  const leaveBatch = () => {
    if (mounted.current) void navigate(pathname, { replace: true, state: null });
  };
  const [created, setCreated] = useState<string | null>(null);
  const [cancelling, setCancelling] = useState<{ md: Markdown; name: string } | null>(null);

  // The print data holds the sticker codes, so it goes straight to the printer: the mutation
  // returns nothing, and neither the query cache nor storage ever holds a code.
  const print = useMutation({
    mutationFn: async (id: string) => {
      const data = await apiFetch<StickerPrint>(`/api/markdowns/${id}/labels`, { method: "POST" });
      printStickers({ stickers: data.labels, size: data.label_size, store });
    },
  });
  const cancel = useMutation({
    mutationFn: (id: string) => apiFetch<unknown>(`/api/markdowns/${id}/cancel`, { method: "POST" }),
    onSettled: () => qc.invalidateQueries({ queryKey: key }),
  });

  const list = useInfiniteQuery({
    queryKey: key,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) =>
      apiFetch<MarkdownPageData>(`/api/markdowns${pageParam ? `?${new URLSearchParams({ cursor: pageParam })}` : ""}`),
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  // The list carries product ids only.
  const products = useQueries({
    queries: [...new Set(items.map((m) => m.product_id))].map((id) => ({
      queryKey: ["products", "detail", id],
      queryFn: () => apiFetch<Product>(`/api/products/${id}`),
    })),
  });
  const names = new Map(products.flatMap((q) => (q.data ? [[q.data.id, displayName(q.data.name, i18n.language)] as const] : [])));
  const money = (minor: number) => formatMoney(minor, store.currency_exponent, store.currency_code, i18n.language);

  return (
    <section aria-labelledby="markdown-title">
      {fromList && <p><Link to={EXPIRY} className="row-link">{t("labels.markdown.backToExpiry")}</Link></p>}
      <h1 id="markdown-title">{t("labels.markdown.title")}</h1>
      <MarkdownForm
        key={batch?.batch_id ?? ""}
        batch={batch}
        onLeaveBatch={leaveBatch}
        onStart={() => {
          setCreated(null);
          print.reset();
        }}
        onCreated={(md) => {
          const made = t("labels.markdown.created", { count: md.label_count });
          setCreated(md.replayed_at ? `${made}. ${alreadyRecorded(md.replayed_at, store.timezone)} ${t("labels.markdown.stillUnsold", { count: md.unsold })}` : made);
          // Made before, so some may have been sold, or cancelled, since.
          if (!md.replayed_at || md.unsold > 0) print.mutate(md.id);
          if (batch) leaveBatch();
        }}
      />
      {created !== null && <p role="status" className="form-note">{created}</p>}
      {print.isError && <p role="alert" className="form-error">{print.error instanceof ApiError && print.error.code === "already_expired" ? t("labels.markdown.pastDate") : apiErrorText(print.error)}</p>}
      {cancel.isError && <p role="alert" className="form-error">{apiErrorText(cancel.error)}</p>}

      <h2>{t("labels.markdown.recent")}</h2>
      {list.isError && <p role="alert" className="form-error">{apiErrorText(list.error)}</p>}
      {items.length > 0 && (
        <StackTable
          columns={[
            { label: t("labels.markdown.product") },
            { label: t("labels.markdown.was"), num: true },
            { label: t("labels.markdown.now"), num: true },
            { label: t("labels.markdown.useByColumn") },
            { label: t("labels.markdown.stickers") },
            { label: t("labels.markdown.created") },
            { label: t("app.actions"), hidden: true },
          ]}
          rows={items.map((md) => {
            const name = names.get(md.product_id) ?? "…";
            return {
              key: md.id,
              cells: [
                <strong dir="auto">{name}</strong>,
                money(md.original_minor),
                money(md.price_minor),
                md.use_by === null ? null : <bdi>{words.day(md.use_by)}</bdi>,
                <>
                  {t("labels.markdown.counts", { unsold: md.unsold, sold: md.sold, voided: md.voided })}
                  {md.cancelled_at && <> <span className="badge">{t("labels.markdown.cancelled")}</span></>}
                </>,
                formatDateTime(md.created_at, i18n.language, store.timezone),
                md.unsold > 0 ? (
                  <div className="row-actions">
                    <button type="button" className="btn" disabled={print.isPending}
                      aria-label={t("labels.markdown.printFor", { name })} onClick={() => print.mutate(md.id)}>
                      {t("labels.markdown.print")}
                    </button>
                    {!md.cancelled_at && (
                      <button type="button" className="btn" disabled={cancel.isPending}
                        aria-label={t("labels.markdown.cancelFor", { name })} onClick={() => setCancelling({ md, name })}>
                        {t("labels.markdown.cancel")}
                      </button>
                    )}
                  </div>
                ) : null,
              ],
            };
          })}
        />
      )}
      {list.isPending && <p className="center-note" role="status">{t("app.loading")}</p>}
      {list.isSuccess && items.length === 0 && <p className="center-note">{t("labels.markdown.none")}</p>}
      {list.hasNextPage && (
        <p className="center-note">
          <button type="button" className="btn" disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>
            {t("app.loadMore")}
          </button>
        </p>
      )}
      {cancelling && (
        <ConfirmDialog
          title={t("labels.markdown.cancelTitle")}
          message={t("labels.markdown.cancelMessage")}
          confirm={t("labels.markdown.cancelConfirm")}
          onConfirm={() => cancel.mutate(cancelling.md.id)}
          onClose={() => setCancelling(null)}
        />
      )}
    </section>
  );
}
