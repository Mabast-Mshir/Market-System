import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Dialog } from "../../components/Dialog";
import { ProductSearchDialog } from "./ProductSearchDialog";

/**
 * A scanned code no product has. This is a choice for the cashier, not an error toast: look
 * the product up by name, or call a supervisor (the screen then keeps a note of what to do).
 */
export function UnknownBarcodePrompt({ code, onAdd, onSupervisor, onClose }: {
  code: string;
  onAdd: (productId: string, quantity: number) => Promise<unknown>;
  onSupervisor: () => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const [searching, setSearching] = useState(false);
  return (
    <>
      <Dialog title={t("till.sell.unknown.title")} onClose={onClose}>
        <div className="till-dialog">
          <p>{t("till.sell.unknown.body")}</p>
          <p className="sell-code"><strong dir="ltr">{code}</strong></p>
          <div className="toolbar">
            <button type="button" data-autofocus className="btn btn--primary till-btn" onClick={() => setSearching(true)}>
              {t("till.sell.unknown.search")}
            </button>
            <button type="button" className="btn till-btn" onClick={onSupervisor}>{t("till.sell.unknown.supervisor")}</button>
          </div>
        </div>
      </Dialog>
      {searching && (
        <ProductSearchDialog onAdd={async (id, q) => { await onAdd(id, q); onClose(); }} onClose={() => setSearching(false)} />
      )}
    </>
  );
}
