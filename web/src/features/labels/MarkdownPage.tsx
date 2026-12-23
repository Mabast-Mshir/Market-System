import { useInfiniteQuery, useMutation, useQueries, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch } from "../../api/client";
import type { components } from "../../api/schema";
import { useAuth } from "../../app/auth";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { amountExample, formatDateTime, formatMoney, parseMoney } from "../../lib/format";
import { displayName, type Product } from "../products/types";
import { ProductPicker } from "../promotions/ProductPicker";
import { parseKgToGrams } from "../till/weight";
import { useCheckoutSettings } from "../tills/api";
import type { Markdown, MarkdownPageData, Sticker } from "./api";
import { printStickers } from "./MarkdownStickers";

type MarkdownIn = components["schemas"]["MarkdownIn"];

/** The server's limit of stickers for one markdown. */
const MAX_STICKERS = 200;
const key = ["markdowns"] as const;

function MarkdownForm({ disabled, onStart, onCreated }: {
  disabled: boolean;
  onStart: () => void;
  onCreated: (md: Markdown) => void;
}) {
  const { t, i18n } = useTranslation();
  const store = useAuth().me!.store;
  const [product, setProduct] = useState<Product | null>(null);
  const [price, setPrice] = useState("");
  const [weight, setWeight] = useState("");
  const [useBy, setUseBy] = useState("");
  const [reason, setReason] = useState("");
  const [count, setCount] = useState("1");
  const [showErrors, setShowErrors] = useState(false);

  const create = useMutation({
    mutationFn: (body: MarkdownIn) => apiFetch<Markdown>("/api/markdowns", { method: "POST", json: body }),
    onSuccess: (md) => {
      setProduct(null);
      setPrice("");
      setWeight("");
      setUseBy("");
      setReason("");
      setCount("1");
      setShowErrors(false);
      onCreated(md);
    },
  });

  const weighed = product?.unit_type === "weight";
  const grams = weighed ? parseKgToGrams(weight) : null;
  const stickers = /^[0-9]+$/.test(count.trim()) ? Number(count) : 0;
  const errors = {
    price: parseMoney(price, store.currency_exponent) === null
      ? t("checkout.amountInvalid", { example: amountExample(store.currency_exponent) })
      : undefined,
    weight: weighed && grams === null ? t("labels.markdown.weightInvalid") : undefined,
    reason: reason.trim() === "" ? t("labels.markdown.required") : undefined,
    count: stickers < 1 || stickers > MAX_STICKERS ? t("labels.markdown.countInvalid") : undefined,
  };
  const shown: Partial<typeof errors> = showErrors ? errors : {};

  function submit(e: FormEvent) {
    e.preventDefault();
    setShowErrors(true);
    if (!product || Object.values(errors).some(Boolean)) return;
    onStart();
    create.mutate({
      product_id: product.id,
      price: price.trim(),
      quantity_grams: grams,
      use_by: useBy || null,
      reason: reason.trim(),
      label_count: stickers,
    });
  }

  return (
    <form className="panel" onSubmit={submit} noValidate aria-label={t("labels.markdown.title")}>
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
          <button type="button" className="btn btn--link" onClick={() => setProduct(null)}>{t("labels.markdown.change")}</button>
        </>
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
      <Field label={t("labels.markdown.useBy")}>
        {(p) => <input {...p} type="date" value={useBy} onChange={(e) => setUseBy(e.target.value)} />}
      </Field>
      <Field label={t("labels.markdown.reason")} error={shown.reason}>
        {(p) => <input {...p} dir="auto" maxLength={200} value={reason} onChange={(e) => setReason(e.target.value)} />}
      </Field>
      <Field label={t("labels.markdown.count")} error={shown.count}>
        {(p) => <input {...p} dir="ltr" inputMode="numeric" value={count} onChange={(e) => setCount(e.target.value)} />}
      </Field>
      {create.isError && <p role="alert" className="form-error">{apiErrorText(create.error)}</p>}
      <button type="submit" className="btn btn--primary" disabled={!product || disabled || create.isPending}>
        {create.isPending ? t("labels.markdown.creating") : t("labels.markdown.create")}
      </button>
    </form>
  );
}

/** Reduced-price stickers: create and print them, reprint the unsold ones, or cancel them. */
export function MarkdownPage() {
  const { t, i18n } = useTranslation();
  const store = useAuth().me!.store;
  const qc = useQueryClient();
  const settings = useCheckoutSettings();
  const [chosenSize, setChosenSize] = useState("58x40"); // used only if the setting cannot be read
  const size = settings.data?.markdown_label_size ?? chosenSize;
  const [created, setCreated] = useState<number | null>(null);
  const [cancelling, setCancelling] = useState<{ md: Markdown; name: string } | null>(null);

  // The print data holds the sticker codes, so it goes straight to the printer: the mutation
  // returns nothing, and neither the query cache nor storage ever holds a code.
  const print = useMutation({
    mutationFn: async (id: string) => {
      const stickers = await apiFetch<Sticker[]>(`/api/markdowns/${id}/labels`, { method: "POST" });
      printStickers({ stickers, size, store });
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
      <h1 id="markdown-title">{t("labels.markdown.title")}</h1>
      {settings.isError && (
        <Field label={t("checkout.stickerSize")} hint={t("labels.settingUnknown")}>
          {(p) => (
            <select {...p} dir="ltr" value={chosenSize} onChange={(e) => setChosenSize(e.target.value)}>
              {["58x40", "50x30", "40x30"].map((s) => (
                <option key={s} value={s}>{t(`labels.size.${s}`)}</option>
              ))}
            </select>
          )}
        </Field>
      )}
      <MarkdownForm
        disabled={settings.isPending}
        onStart={() => {
          setCreated(null);
          print.reset();
        }}
        onCreated={(md) => {
          setCreated(md.label_count);
          print.mutate(md.id);
          void qc.invalidateQueries({ queryKey: key });
        }}
      />
      {created !== null && <p role="status" className="form-note">{t("labels.markdown.created", { count: created })}</p>}
      {print.isError && <p role="alert" className="form-error">{apiErrorText(print.error)}</p>}
      {cancel.isError && <p role="alert" className="form-error">{apiErrorText(cancel.error)}</p>}

      <h2>{t("labels.markdown.recent")}</h2>
      {list.isError && <p role="alert" className="form-error">{apiErrorText(list.error)}</p>}
      <div className="table-scroll">
        <table className="table">
          <thead>
            <tr>
              <th>{t("labels.markdown.product")}</th>
              <th className="num">{t("labels.markdown.was")}</th>
              <th className="num">{t("labels.markdown.now")}</th>
              <th>{t("labels.markdown.useByColumn")}</th>
              <th>{t("labels.markdown.stickers")}</th>
              <th>{t("labels.markdown.created")}</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {items.map((md) => {
              const name = names.get(md.product_id) ?? "…";
              return (
                <tr key={md.id}>
                  <td dir="auto">{name}</td>
                  <td className="num">{money(md.original_minor)}</td>
                  <td className="num">{money(md.price_minor)}</td>
                  <td dir="ltr">{md.use_by ?? "—"}</td>
                  <td>
                    {t("labels.markdown.counts", { unsold: md.unsold, sold: md.sold, voided: md.voided })}
                    {md.cancelled_at && <> <span className="badge">{t("labels.markdown.cancelled")}</span></>}
                  </td>
                  <td>{formatDateTime(md.created_at, i18n.language, store.timezone)}</td>
                  <td>
                    {md.unsold > 0 && (
                      <button type="button" className="btn btn--quiet" disabled={settings.isPending || print.isPending}
                        aria-label={t("labels.markdown.printFor", { name })} onClick={() => print.mutate(md.id)}>
                        {t("labels.markdown.print")}
                      </button>
                    )}
                    {!md.cancelled_at && md.unsold > 0 && (
                      <button type="button" className="btn btn--quiet" disabled={cancel.isPending}
                        aria-label={t("labels.markdown.cancelFor", { name })} onClick={() => setCancelling({ md, name })}>
                        {t("labels.markdown.cancel")}
                      </button>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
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
