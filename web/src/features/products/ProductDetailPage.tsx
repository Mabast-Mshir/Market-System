import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Link, useNavigate, useParams } from "react-router-dom";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { BarcodeEditor } from "./BarcodeEditor";
import { PricePanel } from "./PricePanel";
import { displayName, type Category, type Product, type ProductStatus, type TaxClass, type UnitType } from "./types";

const EXTRA_LOCALES = ["en", "ar"];

function categoryLabel(c: Category, byId: Map<string, Category>, locale: string): string {
  const path: string[] = [];
  for (let cur: Category | undefined = c; cur; cur = cur.parent_id ? byId.get(cur.parent_id) : undefined) {
    path.unshift(displayName(cur.name, locale));
  }
  return path.join(" › ");
}

type Draft = {
  sku: string;
  names: Record<string, string>;
  brand: string;
  plu: string;
  categoryId: string;
  unitType: UnitType;
  taxClass: string;
  status: ProductStatus;
};

function draftOf(p: Product | null): Draft {
  return {
    sku: p?.sku ?? "",
    names: { ...(p?.name ?? {}) },
    brand: p?.brand ?? "",
    plu: p?.plu ?? "",
    categoryId: p?.category_id ?? "",
    unitType: p?.unit_type ?? "each",
    taxClass: p?.tax_class_code ?? "",
    status: p?.status ?? "active",
  };
}

const sameNames = (a: Record<string, string>, b: Record<string, string>) => {
  const ka = Object.keys(a).filter((k) => a[k] !== "");
  const kb = Object.keys(b).filter((k) => b[k] !== "");
  return ka.length === kb.length && ka.every((k) => a[k] === b[k]);
};

function ProductForm({ product }: { product: Product | null }) {
  const { t } = useTranslation();
  const { me, can } = useAuth();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const creating = product === null;
  const canEdit = can("catalogue.edit");
  const defaultLocale = me!.store.default_locale;
  const [draft, setDraft] = useState(() => draftOf(product));
  // The record the draft started from. Changes are diffed against it, not against the latest
  // fetch: a refetch that brings another user's edit must not turn our untouched (older)
  // values into a "change" that would silently revert theirs.
  const [base, setBase] = useState(product);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  const categories = useQuery({ queryKey: ["products", "categories"], queryFn: () => apiFetch<Category[]>("/api/categories") });
  const taxClasses = useQuery({ queryKey: ["products", "tax-classes"], queryFn: () => apiFetch<TaxClass[]>("/api/tax-classes") });
  const byId = new Map((categories.data ?? []).map((c) => [c.id, c]));
  const taxValue = draft.taxClass || (creating ? taxClasses.data?.[0]?.code : undefined) || "";

  const locales = [...new Set([defaultLocale, ...EXTRA_LOCALES, ...Object.keys(draft.names)])];
  const set = <K extends keyof Draft>(k: K, v: Draft[K]) => {
    setSaved(false);
    setDraft((d) => ({ ...d, [k]: v }));
  };

  // Values as the server stores them: trimmed, blank names dropped, blank brand/category null.
  const name = Object.fromEntries(
    Object.entries(draft.names)
      .map(([k, v]) => [k, v.trim()] as const)
      .filter(([, v]) => v !== ""),
  );
  const brand = draft.brand.trim() === "" ? null : draft.brand.trim();
  const plu = draft.plu.trim() === "" ? null : draft.plu.trim();
  const categoryId = draft.categoryId === "" ? null : draft.categoryId;
  // PATCH only what changed, so an untouched locked field is never re-sent.
  const patch: Record<string, unknown> = {};
  if (base) {
    if (!sameNames(name, base.name)) patch.name = name;
    if (brand !== base.brand) patch.brand = brand;
    if (plu !== base.plu) patch.plu = plu;
    if (categoryId !== base.category_id) patch.category_id = categoryId;
    if (draft.unitType !== base.unit_type) patch.unit_type = draft.unitType;
    if (taxValue !== base.tax_class_code) patch.tax_class_code = taxValue;
    if (draft.status !== base.status) patch.status = draft.status;
  }
  const unchanged = !creating && Object.keys(patch).length === 0;

  const save = useMutation({
    mutationFn: async () => {
      if (creating) {
        return apiFetch<Product>("/api/products", {
          method: "POST",
          json: {
            sku: draft.sku.trim(),
            name,
            brand,
            plu,
            category_id: categoryId,
            unit_type: draft.unitType,
            tax_class_code: taxValue,
            status: draft.status,
          },
        });
      }
      return apiFetch<Product>(`/api/products/${product.id}`, { method: "PATCH", json: patch });
    },
    onSuccess: async (saved) => {
      setError(null);
      await queryClient.invalidateQueries({ queryKey: ["products"] });
      if (creating) navigate(`/products/${saved.id}`, { replace: true });
      else {
        setDraft(draftOf(saved)); // show what the server stored (trimmed names etc.)
        setBase(saved);
        setSaved(true);
      }
    },
    onError: (e) => setError(apiErrorText(e)),
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (unchanged) return;
    setSaved(false);
    save.mutate();
  };

  return (
    <form onSubmit={submit} noValidate className="card section">
      {!canEdit && <p className="form-note">{t("products.detail.readOnly")}</p>}
      <fieldset disabled={!canEdit} className="plain">
        <Field label={t("products.detail.sku")}>
          {(p) => (
            <input {...p} dir="ltr" value={draft.sku} readOnly={!creating} onChange={(e) => set("sku", e.target.value)} />
          )}
        </Field>
        <fieldset className="plain">
          <legend>{t("products.detail.namesLegend")}</legend>
          {locales.map((loc) => (
            <Field
              key={loc}
              label={t("products.detail.nameIn", { locale: loc })}
              hint={loc === defaultLocale ? t("products.detail.defaultLocale") : undefined}
            >
              {(p) => (
                <input
                  {...p}
                  dir="auto"
                  lang={loc}
                  required={loc === defaultLocale}
                  value={draft.names[loc] ?? ""}
                  onChange={(e) => set("names", { ...draft.names, [loc]: e.target.value })}
                />
              )}
            </Field>
          ))}
        </fieldset>
        <Field label={t("products.detail.brand")}>
          {(p) => <input {...p} dir="auto" value={draft.brand} onChange={(e) => set("brand", e.target.value)} />}
        </Field>
        <Field label={t("products.detail.plu")} hint={t("products.detail.pluHint")}>
          {(p) => (
            <input
              {...p}
              dir="ltr"
              inputMode="numeric"
              maxLength={6}
              value={draft.plu}
              onChange={(e) => set("plu", e.target.value)}
            />
          )}
        </Field>
        <Field label={t("products.detail.category")}>
          {(p) => (
            <select {...p} value={draft.categoryId} onChange={(e) => set("categoryId", e.target.value)}>
              <option value="">{t("products.detail.noCategory")}</option>
              {(categories.data ?? []).map((c) => (
                <option key={c.id} value={c.id}>
                  {categoryLabel(c, byId, defaultLocale)}
                </option>
              ))}
            </select>
          )}
        </Field>
        <Field label={t("products.detail.unitType")}>
          {(p) => (
            <select {...p} value={draft.unitType} onChange={(e) => set("unitType", e.target.value as UnitType)}>
              <option value="each">{t("products.unit.each")}</option>
              <option value="weight">{t("products.unit.weight")}</option>
            </select>
          )}
        </Field>
        <Field label={t("products.detail.taxClass")}>
          {(p) => (
            <select {...p} value={taxValue} onChange={(e) => set("taxClass", e.target.value)}>
              {taxValue === "" && <option value="">{t("products.detail.noTaxClass")}</option>}
              {(taxClasses.data ?? []).map((c) => (
                <option key={c.code} value={c.code}>
                  {c.name}
                </option>
              ))}
            </select>
          )}
        </Field>
        <Field label={t("products.detail.status")}>
          {(p) => (
            <select {...p} value={draft.status} onChange={(e) => set("status", e.target.value as ProductStatus)}>
              <option value="active">{t("products.status.active")}</option>
              <option value="discontinued">{t("products.status.discontinued")}</option>
            </select>
          )}
        </Field>
      </fieldset>
      {error && <p role="alert" className="form-error">{error}</p>}
      {saved && <p role="status">{t("products.detail.saved")}</p>}
      {canEdit && (
        <button type="submit" className="btn btn--primary" disabled={save.isPending || unchanged}>
          {save.isPending ? t("products.detail.saving") : creating ? t("products.detail.create") : t("products.detail.save")}
        </button>
      )}
    </form>
  );
}

export function ProductDetailPage() {
  const { t } = useTranslation();
  const { can } = useAuth();
  const { id } = useParams();
  const creating = id === undefined;
  const query = useQuery({
    queryKey: ["products", "detail", id],
    queryFn: () => apiFetch<Product>(`/api/products/${id}`),
    enabled: !creating,
  });

  const back = <Link to="/products">{t("products.detail.back")}</Link>;
  if (creating) {
    return (
      <section>
        <p>{back}</p>
        <h1>{t("products.detail.newTitle")}</h1>
        <ProductForm product={null} />
        <p className="form-note">{t("products.barcodes.saveFirst")}</p>
      </section>
    );
  }
  if (query.isError) {
    return (
      <section>
        <p>{back}</p>
        <p role="alert" className="form-error">{apiErrorText(query.error)}</p>
      </section>
    );
  }
  if (!query.data) return <p className="center-note" role="status">{t("products.detail.loading")}</p>;
  const product = query.data;
  return (
    <section>
      <p>{back}</p>
      <h1 dir="auto">{product.sku}</h1>
      <ProductForm key={product.id} product={product} />
      <BarcodeEditor productId={product.id} barcodes={product.barcodes} canEdit={can("catalogue.edit")} />
      <PricePanel productId={product.id} />
    </section>
  );
}
