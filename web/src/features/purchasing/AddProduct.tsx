import { useMutation, useQuery } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { useDebounced } from "../../lib/useDebounced";
import { displayName, type ProductPage } from "../products/types";
import { displayQuantity } from "../stock/display";
import type { Offer } from "../suppliers/types";
import { lineOfOffer, lineOfProduct, type LineDraft } from "./orderForm";

const DEBOUNCE_MS = 250;
const LIMIT = 10;
type Found = { listed: LineDraft[]; others: LineDraft[]; more: boolean };
/** A code with and without its leading zeros is the same one (catalogue/barcodes.py). */
const sameCode = (a: string, b: string) => a.toUpperCase().padStart(14, "0") === b.toUpperCase().padStart(14, "0");

/** Finds products to order by name, code or barcode: what the supplier sells first, then the rest.
 *  A scanned code (ended with Enter) that means one product adds it at once. */
export function AddProduct({ supplier, onAdd }: {
  supplier: { id: string; name: string };
  /** Returns false if the product is on the order already. */
  onAdd: (line: LineDraft) => boolean;
}) {
  const { t, i18n } = useTranslation();
  const { me, can } = useAuth();
  const store = me!.store;
  const lang = i18n.resolvedLanguage ?? "en";
  const seesAll = can("catalogue.view");
  const input = useRef<HTMLInputElement>(null);
  const [text, setText] = useState("");
  const [said, setSaid] = useState("");
  const term = useDebounced(text.trim(), DEBOUNCE_MS);

  // The text goes in the body: a card may be scanned here by mistake, and addresses are logged.
  async function find(search: string): Promise<Found> {
    const offers = await apiFetch<Offer[]>(`/api/suppliers/${supplier.id}/products/search`, {
      method: "POST",
      json: { search, limit: LIMIT },
    });
    const listed = offers.map(lineOfOffer);
    // The catalogue does not know case barcodes: it would go on to look for products by the text.
    const exact = offers.length === 1 && offers[0].case_barcode !== null && sameCode(offers[0].case_barcode, search.trim());
    if (exact) return { listed, others: [], more: false };
    // With more from the supplier than fit here, a product below could be one of them unmarked.
    if (offers.length >= LIMIT || !seesAll) return { listed, others: [], more: offers.length >= LIMIT };
    const page = await apiFetch<ProductPage>("/api/products/search", {
      method: "POST",
      json: { search, limit: LIMIT, status: "active" },
    });
    const own = new Set(offers.map((o) => o.product_id));
    return { listed, others: page.items.filter((p) => !own.has(p.id)).map(lineOfProduct), more: page.next_cursor !== null };
  }
  const results = useQuery({
    queryKey: ["order-search", supplier.id, term],
    queryFn: () => find(term),
    enabled: term !== "",
    gcTime: 0,
  });
  const found = text.trim() !== "" && term !== "" ? results.data : undefined;

  function add(line: LineDraft) {
    const name = displayName(line.name, store.default_locale);
    setSaid(t(onAdd(line) ? (line.known ? "orders.add.added" : "orders.add.addedNew") : "orders.add.already", { name }));
  }
  const scan = useMutation({
    mutationFn: find,
    onSuccess: ({ listed, others }, search) => {
      const all = [...listed, ...others];
      if (all.length === 1) add(all[0]);
      else setText((now) => now || search); // several or none: the list below says so
    },
    onError: (_, search) => setText((now) => now || search),
  });

  const group = (title: string, lines: LineDraft[]) =>
    lines.length > 0 && (
      <>
        <h3>{title}</h3>
        <ul className="found">
          {lines.map((line) => (
            <li key={line.product_id}>
              <button
                type="button"
                className="btn"
                onClick={() => {
                  input.current?.focus(); // this button goes
                  setText("");
                  add(line);
                }}
              >
                <span><bdi>{displayName(line.name, store.default_locale)}</bdi> · <bdi dir="ltr">{line.sku}</bdi></span>
                {line.known && (
                  <small>{t("orders.add.pack", { size: displayQuantity(line.known.pack_size, line.unit_type, lang) })}</small>
                )}
              </button>
            </li>
          ))}
        </ul>
      </>
    );
  const error = scan.error ?? results.error;

  return (
    <div className="add-product">
      <Field label={t("orders.add.label")} hint={t("orders.add.hint")}>
        {(p) => (
          <input
            {...p}
            ref={input}
            type="search"
            dir="auto"
            autoComplete="off"
            value={text}
            onChange={(e) => {
              setSaid("");
              setText(e.target.value);
            }}
            onKeyDown={(e) => {
              if (e.key !== "Enter") return;
              e.preventDefault(); // not the order's Save
              const search = text.trim();
              if (search === "") return;
              setText(""); // free for the next scan
              scan.mutate(search);
            }}
          />
        )}
      </Field>
      <p role="status" className="form-note">{said || (scan.isPending ? t("app.loading") : "")}</p>
      {error && <p role="alert" className="form-error">{apiErrorText(error)}</p>}
      {found && found.listed.length + found.others.length === 0 && <p className="form-note">{t("orders.add.none")}</p>}
      {found && group(t("orders.add.listed", { supplier: supplier.name }), found.listed)}
      {found && group(t("orders.add.others"), found.others)}
      {found?.more && <p className="form-note">{t("orders.add.more")}</p>}
    </div>
  );
}
