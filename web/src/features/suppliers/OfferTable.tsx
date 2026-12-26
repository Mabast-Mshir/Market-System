import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { StackTable } from "../../components/StackTable";
import { formatUnitCost } from "../../lib/cost";
import { apiErrorText } from "../../lib/errors";
import { formatMoney } from "../../lib/format";
import { displayName } from "../products/types";
import { displayQuantity } from "../stock/display";
import { OfferDialog } from "./OfferDialog";
import type { Offer } from "./types";
import { timeoutSignal } from "../../lib/timeoutSignal";
import { ALWAYS, WRITE_MS } from "../goods-in/receiptData";
import { refreshSupply } from "./refreshSupply";

/** Supplier rows, each named by the other side: the products of a supplier, or the suppliers of a
 *  product. Costs are shown only with costs.view. */
export function OfferTable({ offers, by, onRemoved }: {
  offers: Offer[];
  by: "supplier" | "product";
  /** The row and its buttons are going: the page takes the focus. */
  onRemoved: () => void;
}) {
  const { t, i18n } = useTranslation();
  const { me, can } = useAuth();
  const queryClient = useQueryClient();
  const store = me!.store;
  const lang = i18n.resolvedLanguage ?? "en";
  const costs = can("costs.view");
  const canManage = can("suppliers.manage");
  const [editing, setEditing] = useState<Offer | null>(null);
  const [removing, setRemoving] = useState<Offer | null>(null);

  const remove = useMutation({
    ...ALWAYS,
    mutationFn: (o: Offer) => apiFetch(`/api/suppliers/${o.supplier_id}/products/${o.product_id}`, { method: "DELETE", signal: timeoutSignal(WRITE_MS) }),
    onSuccess: onRemoved,
    onSettled: () => refreshSupply(queryClient),
  });

  const codeOf = (o: Offer) => (by === "product" ? o.sku : o.supplier_code);
  const nameOf = (o: Offer) => (by === "product" ? displayName(o.name, store.default_locale) : o.supplier_name);
  const columns = [
    { label: t(by === "product" ? "suppliers.offer.product" : "suppliers.offer.supplier") },
    { label: t("suppliers.offer.supplierSku") },
    { label: t("suppliers.offer.packSize"), num: true },
    ...(costs ? [{ label: t("suppliers.offer.packCost"), num: true }, { label: t("suppliers.offer.unitCost"), num: true }] : []),
    { label: t("suppliers.offer.caseBarcode") },
    ...(canManage ? [{ label: t("app.actions"), hidden: true }] : []),
  ];

  const rows = offers.map((o) => {
    const code = <span dir="ltr">{codeOf(o)}</span>;
    const link = by === "supplier" ? `/suppliers/${o.supplier_id}` : can("catalogue.view") ? `/products/${o.product_id}` : null;
    return {
      key: `${o.supplier_id}/${o.product_id}`,
      cells: [
        <>
          {link ? <Link to={link} className="row-link">{code}</Link> : code} <bdi>{nameOf(o)}</bdi>{" "}
          {o.is_preferred && <span className="badge">{t("suppliers.offer.preferred")}</span>}{" "}
          {by === "supplier" && !o.supplier_active && <span className="badge badge--warn">{t("suppliers.inactive")}</span>}
        </>,
        o.supplier_sku === null ? "—" : <span dir="ltr">{o.supplier_sku}</span>,
        displayQuantity(o.pack_size, o.unit_type, lang),
        ...(costs
          ? [
              o.pack_cost_minor === null ? "—" : formatMoney(o.pack_cost_minor, store.currency_exponent, store.currency_code, lang),
              o.unit_cost_micro === null
                ? "—"
                : t(`suppliers.offer.per.${o.unit_type}`, { cost: formatUnitCost(o.unit_cost_micro, o.unit_type, store, lang) }),
            ]
          : []),
        o.case_barcode === null ? "—" : <span dir="ltr">{o.case_barcode}</span>,
        ...(canManage
          ? [
              <div className="row-actions">
                <button type="button" className="btn" aria-label={t("suppliers.offer.editNamed", { name: codeOf(o) })} onClick={() => setEditing(o)}>
                  {t("suppliers.offer.edit")}
                </button>
                {/* Without costs.view nobody can tell here whether a cost would be lost, which the server refuses. */}
                {costs && (
                  <button
                    type="button"
                    className="btn"
                    aria-label={t("suppliers.offer.removeNamed", { name: codeOf(o) })}
                    disabled={remove.isPending}
                    onClick={() => setRemoving(o)}
                  >
                    {t("suppliers.offer.remove")}
                  </button>
                )}
              </div>,
            ]
          : []),
      ],
    };
  });

  return (
    <>
      <StackTable columns={columns} rows={rows} />
      {remove.isError && <p role="alert" className="form-error">{apiErrorText(remove.error)}</p>}
      {editing && (
        <OfferDialog
          supplier={{ id: editing.supplier_id, name: editing.supplier_name, active: editing.supplier_active }}
          product={{ id: editing.product_id, sku: editing.sku, name: editing.name, unit_type: editing.unit_type }}
          offer={editing}
          onClose={() => setEditing(null)}
        />
      )}
      {removing && (
        <ConfirmDialog
          title={t("suppliers.offer.removeTitle")}
          message={t("suppliers.offer.removeConfirm", {
            supplier: removing.supplier_name,
            product: displayName(removing.name, store.default_locale),
          })}
          confirm={t("suppliers.offer.remove")}
          onConfirm={() => remove.mutate(removing)}
          onClose={() => setRemoving(null)}
        />
      )}
    </>
  );
}
