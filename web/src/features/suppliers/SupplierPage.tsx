import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Link, useNavigate, useParams } from "react-router-dom";
import { ApiError, apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { useFocusInvalid } from "../../lib/focus";
import type { Product } from "../products/types";
import { ProductPicker } from "../promotions/ProductPicker";
import { OfferDialog } from "./OfferDialog";
import { OfferTable } from "./OfferTable";
import type { Offer, OfferPage, Supplier, SupplierIn, Supply } from "./types";
import { timeoutSignal } from "../../lib/timeoutSignal";
import { ALWAYS, read, WRITE_MS } from "../goods-in/receiptData";
import { refreshSupply } from "./refreshSupply";
import { toAscii } from "../../lib/format";

const TEXTS = ["contact_name", "phone", "email", "address", "notes"] as const;
type Draft = Record<"code" | "name" | "lead_time" | (typeof TEXTS)[number], string> & { active: boolean };

const draftOf = (s: Supplier | null): Draft => ({
  code: s?.code ?? "",
  name: s?.name ?? "",
  contact_name: s?.contact_name ?? "",
  phone: s?.phone ?? "",
  email: s?.email ?? "",
  address: s?.address ?? "",
  notes: s?.notes ?? "",
  lead_time: String(s?.lead_time_days ?? 1),
  active: s?.active ?? true,
});

function bodyOf(d: Draft): SupplierIn {
  const texts = Object.fromEntries(TEXTS.map((k) => [k, d[k].trim() || null]));
  return { code: d.code.trim(), name: d.name.trim(), ...texts, lead_time_days: Number(toAscii(d.lead_time.trim())), active: d.active };
}

/** The field each refusal of the server is about. */
const FIELD_OF: Record<string, keyof Draft> = {
  supplier_code_invalid: "code",
  supplier_code_taken: "code",
  name_invalid: "name",
  phone_invalid: "phone",
  email_invalid: "email",
  lead_time_invalid: "lead_time",
};

function SupplierForm({ supplier }: { supplier: Supplier | null }) {
  const { t } = useTranslation();
  const { can } = useAuth();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const canEdit = can("suppliers.manage");
  const [draft, setDraft] = useState(() => draftOf(supplier));
  // What the draft started from: a later fetch must not turn untouched values into changes.
  const [base, setBase] = useState(supplier);
  const [error, setError] = useState<{ text: string; field?: keyof Draft } | null>(null);
  const form = useRef<HTMLFormElement>(null);
  useFocusInvalid(form, error);

  const before = bodyOf(draftOf(base));
  const body = bodyOf(draft);
  const changed = Object.fromEntries(
    (Object.keys(body) as (keyof SupplierIn)[]).filter((k) => body[k] !== before[k]).map((k) => [k, body[k]]),
  );
  const unchanged = base !== null && Object.keys(changed).length === 0;

  const save = useMutation({
    ...ALWAYS,
    mutationFn: async () => {
      if (base === null) return apiFetch<Supplier>("/api/suppliers", { method: "POST", json: body, signal: timeoutSignal(WRITE_MS) });
      // PUT replaces every field: send what is stored now with only our own changes on top.
      const latest = await read<Supplier>(`/api/suppliers/${base.id}`);
      const json = { ...bodyOf(draftOf(latest)), ...changed };
      return apiFetch<Supplier>(`/api/suppliers/${base.id}`, { method: "PUT", json, signal: timeoutSignal(WRITE_MS) });
    },
    onSuccess: async (saved) => {
      // Whether it is active also decides who is preferred for its products.
      await refreshSupply(queryClient);
      if (base === null) return navigate(`/suppliers/${saved.id}`, { replace: true });
      setDraft(draftOf(saved));
      setBase(saved);
    },
    onError: (e) => setError({ text: apiErrorText(e), field: e instanceof ApiError ? FIELD_OF[e.code] : undefined }),
  });

  const set = <K extends keyof Draft>(k: K, v: Draft[K]) => {
    save.reset();
    setDraft((d) => ({ ...d, [k]: v }));
  };

  function submit(e: FormEvent) {
    e.preventDefault();
    if (save.isPending) return;
    if (!/^\d{1,3}$/.test(toAscii(draft.lead_time.trim())) || body.lead_time_days > 365) {
      return setError({ text: t("errors.lead_time_invalid"), field: "lead_time" });
    }
    setError(null);
    save.mutate();
  }

  const input = (k: Exclude<keyof Draft, "active">, label: string, props: React.ComponentProps<"input"> = {}, hint?: string) => (
    <Field label={t(label)} hint={hint} invalid={error?.field === k}>
      {(p) => <input {...p} dir="auto" autoComplete="off" {...props} value={draft[k]} onChange={(e) => set(k, e.target.value)} />}
    </Field>
  );
  const area = (k: "address" | "notes", label: string, maxLength: number) => (
    <Field label={t(label)}>
      {(p) => <textarea {...p} dir="auto" rows={3} maxLength={maxLength} value={draft[k]} onChange={(e) => set(k, e.target.value)} />}
    </Field>
  );

  return (
    <form ref={form} onSubmit={submit} noValidate className="card section" aria-label={t("suppliers.details")}>
      {!canEdit && <p className="form-note">{t("suppliers.readOnly")}</p>}
      <fieldset disabled={!canEdit} className="plain">
        {input("code", "suppliers.code", { dir: "ltr", maxLength: 20 }, t("suppliers.codeHint"))}
        {input("name", "suppliers.name", { maxLength: 120 })}
        {input("contact_name", "suppliers.contactName", { maxLength: 120 })}
        {input("phone", "suppliers.phone", { dir: "ltr", inputMode: "tel", maxLength: 20 })}
        {input("email", "suppliers.email", { dir: "ltr", type: "email" })}
        {area("address", "suppliers.address", 500)}
        {input("lead_time", "suppliers.leadTime", { dir: "ltr", inputMode: "numeric", maxLength: 3 }, t("suppliers.leadTimeHint"))}
        {area("notes", "suppliers.notes", 1000)}
        {base !== null && (
          <>
            <label className="check">
              <input type="checkbox" checked={draft.active} onChange={(e) => set("active", e.target.checked)} />
              {t("suppliers.active")}
            </label>
            {!draft.active && <p className="form-note">{t("suppliers.inactiveNote")}</p>}
          </>
        )}
      </fieldset>
      {error && <p role="alert" className="form-error">{error.text}</p>}
      {save.isSuccess && unchanged && <p role="status">{t("suppliers.saved")}</p>}
      {canEdit && (
        <button type="submit" className="btn btn--primary" disabled={save.isPending || unchanged}>
          {t(base === null ? "suppliers.create" : "suppliers.save")}
        </button>
      )}
    </form>
  );
}

function SupplierProducts({ supplier }: { supplier: Supplier }) {
  const { t } = useTranslation();
  const { can } = useAuth();
  const title = useRef<HTMLHeadingElement>(null);
  const [adding, setAdding] = useState<{ product: Product; offer: Offer | null } | null>(null);
  const query = useInfiniteQuery({
    queryKey: ["suppliers", "products", supplier.id],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => {
      const params = new URLSearchParams({ limit: "50" });
      if (pageParam) params.set("cursor", pageParam);
      return apiFetch<OfferPage>(`/api/suppliers/${supplier.id}/products?${params}`);
    },
    getNextPageParam: (last) => last.next_cursor,
  });
  // The product may be sold by this supplier already, on a page not loaded here: then it is
  // edited, not written over with an empty form.
  const pick = useMutation({
    mutationFn: async (product: Product) => {
      const supply = await apiFetch<Supply>(`/api/products/${product.id}/supply`);
      return { product, offer: supply.suppliers?.find((o) => o.supplier_id === supplier.id) ?? null };
    },
    onSuccess: setAdding,
  });
  const offers = query.data?.pages.flatMap((p) => p.items) ?? [];

  return (
    <section aria-labelledby="supplier-products" className="section section--wide">
      <h2 id="supplier-products" ref={title} tabIndex={-1}>{t("suppliers.products")}</h2>
      {can("suppliers.manage") && can("catalogue.view") && (
        <ProductPicker label={t("suppliers.addProduct")} onPick={(p) => pick.mutate(p)} />
      )}
      {pick.isError && <p role="alert" className="form-error">{apiErrorText(pick.error)}</p>}
      {query.isError && <p role="alert" className="form-error">{apiErrorText(query.error)}</p>}
      {query.isPending && <p role="status" className="form-note">{t("app.loading")}</p>}
      {query.isSuccess && offers.length === 0 && <p>{t("suppliers.noProducts")}</p>}
      {offers.length > 0 && <OfferTable offers={offers} by="product" onRemoved={() => title.current?.focus()} />}
      {query.hasNextPage && (
        <p className="center-note">
          <button type="button" className="btn" disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>
            {t("app.loadMore")}
          </button>
        </p>
      )}
      {adding && <OfferDialog supplier={supplier} product={adding.product} offer={adding.offer} onClose={() => setAdding(null)} />}
    </section>
  );
}

export function SupplierPage() {
  const { t } = useTranslation();
  const { id } = useParams();
  const query = useQuery({
    queryKey: ["suppliers", "detail", id],
    queryFn: () => apiFetch<Supplier>(`/api/suppliers/${id}`),
    enabled: id !== undefined,
  });
  const back = <p><Link to="/suppliers" className="row-link">{t("suppliers.back")}</Link></p>;
  if (id === undefined) {
    return (
      <section>
        {back}
        <h1>{t("suppliers.new")}</h1>
        <SupplierForm key="new" supplier={null} />
      </section>
    );
  }
  if (query.isError && !query.data) {
    return <section>{back}<p role="alert" className="form-error">{apiErrorText(query.error)}</p></section>;
  }
  if (!query.data) return <p role="status" className="center-note">{t("app.loading")}</p>;
  const supplier = query.data;
  return (
    <section>
      {back}
      <h1>
        <bdi>{supplier.name}</bdi> {!supplier.active && <span className="badge badge--warn">{t("suppliers.inactive")}</span>}
      </h1>
      <SupplierForm key={supplier.id} supplier={supplier} />
      <SupplierProducts key={`products-${supplier.id}`} supplier={supplier} />
    </section>
  );
}
