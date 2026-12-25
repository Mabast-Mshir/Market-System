import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { ApiError, apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { useFocusInvalid } from "../../lib/focus";
import { baseUnitsText, parseBaseUnits } from "../stock/quantity";
import { OfferDialog } from "../suppliers/OfferDialog";
import { OfferTable } from "../suppliers/OfferTable";
import { SUPPLIER_READ, type Supplier, type SupplierPageOut, type Supply, type SupplyIn } from "../suppliers/types";
import { choiceOf, inheritedExpiry, settingOf, type ExpiryChoice } from "./expiry";
import type { Category, Product } from "./types";

/** The active suppliers, every page of them. */
async function activeSuppliers(): Promise<Supplier[]> {
  const found: Supplier[] = [];
  let cursor: string | null = null;
  do {
    const params = new URLSearchParams({ limit: "200" });
    if (cursor) params.set("cursor", cursor);
    const page: SupplierPageOut = await apiFetch<SupplierPageOut>(`/api/suppliers?${params}`);
    found.push(...page.items.filter((s) => s.active));
    cursor = page.next_cursor;
  } while (cursor);
  return found;
}

function AddSupplier({ product, listed }: { product: Product; listed: Set<string> }) {
  const { t } = useTranslation();
  const [picked, setPicked] = useState<Supplier | null>(null);
  const suppliers = useQuery({ queryKey: ["suppliers", "active"], queryFn: activeSuppliers });
  const choices = (suppliers.data ?? []).filter((s) => !listed.has(s.id));
  return (
    <>
      {suppliers.isError && <p role="alert" className="form-error">{apiErrorText(suppliers.error)}</p>}
      <Field label={t("supply.addSupplier")} hint={suppliers.isSuccess && choices.length === 0 ? t("supply.noMoreSuppliers") : undefined}>
        {(p) => (
          <select {...p} value="" onChange={(e) => setPicked(choices.find((s) => s.id === e.target.value) ?? null)}>
            <option value="">{t("supply.chooseSupplier")}</option>
            {choices.map((s) => <option key={s.id} value={s.id}>{`${s.code} · ${s.name}`}</option>)}
          </select>
        )}
      </Field>
      {picked && <OfferDialog supplier={picked} product={product} offer={null} onClose={() => setPicked(null)} />}
    </>
  );
}

/** Who supplies a product, when to order more, and whether its expiry dates are recorded. */
export function SupplyPanel({ product }: { product: Product }) {
  const { t } = useTranslation();
  const { can } = useAuth();
  const queryClient = useQueryClient();
  const canRead = SUPPLIER_READ.some(can);
  const canManage = can("suppliers.manage");
  const canTrack = can("catalogue.edit");
  const unit = product.unit_type;
  const supplyKey = ["products", "supply", product.id];

  const supply = useQuery({
    queryKey: supplyKey,
    queryFn: () => apiFetch<Supply>(`/api/products/${product.id}/supply`),
    enabled: canRead,
  });
  const categories = useQuery({ queryKey: ["products", "categories"], queryFn: () => apiFetch<Category[]>("/api/categories") });

  // null: not touched, so the field shows what is stored now, also after a refetch
  const [min, setMin] = useState<string | null>(null);
  const [reorder, setReorder] = useState<string | null>(null);
  const [track, setTrack] = useState<ExpiryChoice | null>(null);
  const [error, setError] = useState<{ text: string; fields: ("min" | "reorder")[] } | null>(null);
  const form = useRef<HTMLFormElement>(null);
  const suppliersTitle = useRef<HTMLHeadingElement>(null);
  useFocusInvalid(form, error);

  const levels = supply.data?.levels;
  const stored = {
    min: levels ? baseUnitsText(levels.min_level, unit) : "",
    reorder: levels ? baseUnitsText(levels.reorder_level, unit) : "",
    track: choiceOf(product.track_expiry),
  };
  const shown = { min: min ?? stored.min, reorder: reorder ?? stored.reorder, track: track ?? stored.track };
  const levelsChanged = shown.min.trim() !== stored.min || shown.reorder.trim() !== stored.reorder;
  const trackChanged = shown.track !== stored.track;

  const save = useMutation({
    mutationFn: (body: SupplyIn) => apiFetch<Supply>(`/api/products/${product.id}/supply`, { method: "PUT", json: body }),
    onSuccess: async (saved) => {
      if (canRead) queryClient.setQueryData(supplyKey, saved);
      await queryClient.invalidateQueries({ queryKey: ["products"] });
      setMin(null);
      setReorder(null);
      setTrack(null);
    },
    onError: (e) => {
      const levels = e instanceof ApiError && e.code === "levels_invalid";
      setError({ text: apiErrorText(e), fields: levels ? ["reorder"] : [] });
    },
  });

  if (!canRead && !canTrack) return null;

  function edit<T>(set: (v: T) => void) {
    return (v: T) => {
      save.reset();
      setError(null);
      set(v);
    };
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    const body: SupplyIn = {};
    if (levelsChanged) {
      const both = ["min", "reorder"] as const;
      const empty = both.filter((k) => shown[k].trim() === "");
      const levels = { min_level: parseBaseUnits(shown.min, unit), reorder_level: parseBaseUnits(shown.reorder, unit) };
      const { min_level, reorder_level } = levels;
      if (empty.length === 2) body.levels = null;
      else if (empty.length === 1) return setError({ text: t("supply.bothLevels"), fields: empty });
      else if (min_level === null || reorder_level === null) {
        return setError({
          text: t(`supply.levelInvalid.${unit}`),
          fields: both.filter((k) => levels[`${k}_level`] === null),
        });
      } else body.levels = { min_level, reorder_level };
    }
    if (trackChanged) body.track_expiry = settingOf(shown.track);
    setError(null);
    save.mutate(body);
  }

  const byId = new Map((categories.data ?? []).map((c) => [c.id, c]));
  const inherited = inheritedExpiry(product.category_id, byId);
  const asCategory = categories.isSuccess
    ? t("supply.asCategoryNow", { now: t(inherited ? "supply.yes" : "supply.no").toLocaleLowerCase() })
    : t("supply.asCategory");
  const offers = supply.data?.suppliers;

  return (
    <section className="card section" aria-labelledby="supply-title">
      <h2 id="supply-title">{t("supply.title")}</h2>
      {supply.isError && <p role="alert" className="form-error">{apiErrorText(supply.error)}</p>}
      {canRead && supply.isPending && <p role="status" className="form-note">{t("app.loading")}</p>}
      {offers && (
        <>
          <h3 ref={suppliersTitle} tabIndex={-1}>{t("supply.suppliers")}</h3>
          {offers.length === 0 && <p>{t("supply.noSuppliers")}</p>}
          {offers.length > 0 && <OfferTable offers={offers} by="supplier" onRemoved={() => suppliersTitle.current?.focus()} />}
          {offers.length > 0 && supply.data?.preferred_supplier_id === null && (
            <p className="form-note">{t("supply.nonePreferred")}</p>
          )}
          {canManage && <AddSupplier product={product} listed={new Set(offers.map((o) => o.supplier_id))} />}
        </>
      )}
      <form ref={form} onSubmit={submit} noValidate aria-label={t("supply.levelsTitle")}>
        <h3>{t("supply.levelsTitle")}</h3>
        {supply.data && (canManage ? (
          <>
            <Field label={t(`supply.min.${unit}`)} hint={t("supply.minHint")} invalid={error?.fields.includes("min")}>
              {(p) => <input {...p} dir="ltr" inputMode="decimal" autoComplete="off" value={shown.min} onChange={(e) => edit(setMin)(e.target.value)} />}
            </Field>
            <Field label={t(`supply.reorder.${unit}`)} hint={t("supply.reorderHint")} invalid={error?.fields.includes("reorder")}>
              {(p) => <input {...p} dir="ltr" inputMode="decimal" autoComplete="off" value={shown.reorder} onChange={(e) => edit(setReorder)(e.target.value)} />}
            </Field>
          </>
        ) : (
          <dl className="facts">
            <div><dt>{t(`supply.min.${unit}`)}</dt><dd dir="ltr">{stored.min || "—"}</dd></div>
            <div><dt>{t(`supply.reorder.${unit}`)}</dt><dd dir="ltr">{stored.reorder || "—"}</dd></div>
          </dl>
        ))}
        <Field label={t("supply.track")} hint={canTrack ? t("supply.trackHint") : undefined}>
          {(p) => (
            <select {...p} value={shown.track} disabled={!canTrack} onChange={(e) => edit(setTrack)(e.target.value as ExpiryChoice)}>
              <option value="inherit">{asCategory}</option>
              <option value="yes">{t("supply.yes")}</option>
              <option value="no">{t("supply.no")}</option>
            </select>
          )}
        </Field>
        {error && <p role="alert" className="form-error">{error.text}</p>}
        {save.isSuccess && !levelsChanged && !trackChanged && <p role="status">{t("supply.saved")}</p>}
        {(canManage || canTrack) && (
          <button type="submit" className="btn btn--primary" disabled={save.isPending || !(levelsChanged || trackChanged)}>
            {t("supply.saveLevels")}
          </button>
        )}
      </form>
    </section>
  );
}
