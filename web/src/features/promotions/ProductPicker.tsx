import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { useDebounced } from "../../lib/useDebounced";
import { displayName, type Product } from "../products/types";
import { useProductSearch } from "../products/useProductSearch";

const DEBOUNCE_MS = 250;

/** Searches active products by name, SKU or barcode; picking one clears the search. */
export function ProductPicker({ label, onPick }: { label: string; onPick: (product: Product) => void }) {
  const { t, i18n } = useTranslation();
  const input = useRef<HTMLInputElement>(null);
  const [text, setText] = useState("");
  const term = useDebounced(text.trim(), DEBOUNCE_MS);
  const results = useProductSearch(term, { limit: 10 });
  const items = text.trim() !== "" ? results.data?.items : undefined;

  return (
    <div>
      <Field label={label}>
        {(p) => (
          <input
            {...p}
            ref={input}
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
                  input.current?.focus(); // this button goes; a dialog opened now gives focus back here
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
