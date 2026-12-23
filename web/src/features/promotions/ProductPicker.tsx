import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch } from "../../api/client";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { useDebounced } from "../../lib/useDebounced";
import { displayName, type Product, type ProductPage } from "../products/types";

const DEBOUNCE_MS = 250;

/** Searches active products by name, SKU or barcode; picking one clears the search. */
export function ProductPicker({ label, onPick }: { label: string; onPick: (product: Product) => void }) {
  const { t, i18n } = useTranslation();
  const [text, setText] = useState("");
  const term = useDebounced(text.trim(), DEBOUNCE_MS);
  const results = useQuery({
    queryKey: ["products", "picker", term],
    enabled: term !== "",
    queryFn: () =>
      apiFetch<ProductPage>(`/api/products?${new URLSearchParams({ search: term, limit: "10", status: "active" })}`),
  });
  const items = text.trim() !== "" ? results.data?.items : undefined;

  return (
    <div>
      <Field label={label}>
        {(p) => (
          <input
            {...p}
            type="search"
            dir="auto"
            autoComplete="off"
            value={text}
            onChange={(e) => setText(e.target.value)}
            // Enter in a search box must not submit the surrounding form.
            onKeyDown={(e) => e.key === "Enter" && e.preventDefault()}
          />
        )}
      </Field>
      {results.isError && <p role="alert" className="form-error">{apiErrorText(results.error)}</p>}
      {items && items.length === 0 && <p className="form-note">{t("promotions.noProducts")}</p>}
      {items && items.length > 0 && (
        <ul className="chips">
          {items.map((product) => (
            <li key={product.id}>
              <button
                type="button"
                className="btn btn--quiet"
                onClick={() => {
                  onPick(product);
                  setText("");
                }}
              >
                <span dir="auto">{displayName(product.name, i18n.language)}</span> · <span dir="ltr">{product.sku}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
