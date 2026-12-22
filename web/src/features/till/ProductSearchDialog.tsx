import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { ApiError, apiFetch } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { apiErrorText } from "../../lib/errors";
import { useDebounced } from "../../lib/useDebounced";
import { displayName, type Product, type ProductPage } from "../products/types";
import { useTillMoney } from "./useTillSession";
import { WeightDialog } from "./WeightDialog";

const DEBOUNCE_MS = 250;

/**
 * Finds a product by name, SKU or barcode and adds it (F2, or from the unknown-barcode prompt).
 * A product sold by weight asks for the weight first. Adds go through POST /current/lines.
 */
export function ProductSearchDialog({ onAdd, onClose }: {
  onAdd: (productId: string, quantity: number) => Promise<unknown>;
  onClose: () => void;
}) {
  const { t, i18n } = useTranslation();
  const money = useTillMoney();
  const [text, setText] = useState("");
  const [weighing, setWeighing] = useState<Product | null>(null);
  const [error, setError] = useState<string | null>(null);
  const term = useDebounced(text.trim(), DEBOUNCE_MS);
  const results = useQuery({
    queryKey: ["till", "products", term],
    enabled: term !== "",
    queryFn: () => apiFetch<ProductPage>(`/api/products?${new URLSearchParams({ search: term, limit: "20", status: "active" })}`),
  });

  async function add(p: Product, quantity: number) {
    setError(null);
    await onAdd(p.id, quantity);
    onClose();
  }
  async function pick(p: Product) {
    if (p.unit_type === "weight") return setWeighing(p);
    try {
      await add(p, 1);
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 401)) setError(apiErrorText(err));
    }
  }

  return (
    <>
      <Dialog title={t("till.sell.search.title")} onClose={onClose}>
        <div className="till-dialog">
          <div className="field">
            <label htmlFor="till-product-search">{t("till.sell.search.label")}</label>
            <input id="till-product-search" type="search" data-autofocus dir="auto" autoComplete="off" value={text}
              onChange={(e) => setText(e.target.value)} />
          </div>
          {error && <p role="alert" className="form-error">{error}</p>}
          {results.isError && <p role="alert" className="form-error">{apiErrorText(results.error)}</p>}
          {term !== "" && results.data && results.data.items.length === 0 && <p>{t("till.sell.search.none")}</p>}
          <ul className="sell-results">
            {term !== "" && results.data?.items.map((p) => (
              <li key={p.id}>
                <button type="button" className="btn till-btn sell-results__item" onClick={() => void pick(p)}>
                  <span>{displayName(p.name, i18n.language)}</span>
                  <span dir="ltr" className="sell-results__meta">
                    {p.sku} · {p.current_price_minor === null ? "—" : money(p.current_price_minor)}
                  </span>
                </button>
              </li>
            ))}
          </ul>
          <div className="toolbar">
            <button type="button" className="btn till-btn" onClick={onClose}>{t("till.sell.cancel")}</button>
          </div>
        </div>
      </Dialog>
      {weighing && (
        <WeightDialog onSubmit={(grams) => add(weighing, grams)} onClose={() => setWeighing(null)} />
      )}
    </>
  );
}
