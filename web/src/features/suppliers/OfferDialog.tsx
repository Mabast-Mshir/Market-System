import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { ApiError, apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { formatUnitCost, unitCostMicro } from "../../lib/cost";
import { apiErrorText } from "../../lib/errors";
import { amountExample, formatMajor, parseMoney } from "../../lib/format";
import { displayName, type Product } from "../products/types";
import { baseUnitsText, parseBaseUnits, toAscii } from "../stock/quantity";
import type { Offer, OfferIn, Supplier } from "./types";

const MAX_PACK_SIZE = 1_000_000;
const MAX_PACK_COST_MINOR = 10 ** 12;

/** Why a case barcode was refused, as the 409's details tell it; undefined for another error. */
function caseProblem(e: unknown): string | undefined {
  if (!(e instanceof ApiError)) return undefined;
  if (e.code === "invalid_barcode") return "errors.invalid_barcode";
  if (e.code !== "code_in_use") return undefined;
  const { kind, reason } = (e.details ?? {}) as { kind?: string; reason?: string };
  if (kind === "case" && reason === "product") return "suppliers.offer.caseOfOther";
  if (kind === "case" && reason === "pack_size") return "errors.case_pack_size";
  if (kind === "product") return "suppliers.offer.caseIsProduct";
  return "errors.code_in_use";
}

/** Adds a product to a supplier, or edits how that supplier sells it (`offer`). */
export function OfferDialog({ supplier, product, offer, onClose }: {
  supplier: Pick<Supplier, "id" | "name" | "active">;
  product: Pick<Product, "id" | "sku" | "name" | "unit_type">;
  offer: Offer | null;
  onClose: () => void;
}) {
  const { t, i18n } = useTranslation();
  const { me, can } = useAuth();
  const queryClient = useQueryClient();
  const store = me!.store;
  const unit = product.unit_type;
  const costs = can("costs.view");
  // The server refuses a new pack size where a cost is known, and only costs.view tells where.
  const canResize = offer === null || costs;

  const storedCost = offer?.pack_cost_minor ?? null;
  const [pack, setPack] = useState(offer ? baseUnitsText(offer.pack_size, unit) : "");
  const [cost, setCost] = useState(storedCost === null ? "" : formatMajor(storedCost, store.currency_exponent));
  const [sku, setSku] = useState(offer?.supplier_sku ?? "");
  const [caseCode, setCaseCode] = useState(offer?.case_barcode ?? "");
  const [preferred, setPreferred] = useState(offer?.is_preferred ?? false);
  const [invalid, setInvalid] = useState<"pack" | "cost" | null>(null);

  const units = parseBaseUnits(pack, unit);
  const packSize = units !== null && units >= 1 && units <= MAX_PACK_SIZE ? units : null;
  const typed = cost.trim() === "" ? null : parseMoney(toAscii(cost), store.currency_exponent);
  const packCost = typed !== null && typed <= MAX_PACK_COST_MINOR ? typed : null;

  const save = useMutation({
    mutationFn: (body: OfferIn) =>
      apiFetch<Offer>(`/api/suppliers/${supplier.id}/products/${product.id}`, { method: "PUT", json: body }),
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["suppliers"] }),
        queryClient.invalidateQueries({ queryKey: ["products"] }),
      ]);
      onClose();
    },
  });
  const refusedCase = caseProblem(save.error);

  function submit(e: FormEvent) {
    e.preventDefault();
    if (save.isPending) return;
    if (packSize === null) return setInvalid("pack");
    if (costs && cost.trim() !== "" && packCost === null) return setInvalid("cost");
    setInvalid(null);
    const body: OfferIn = {
      supplier_sku: sku.trim() || null,
      pack_size: packSize,
      case_barcode: caseCode.trim() || null,
    };
    // What is left out stays as it is stored: a delivery may have brought a newer cost meanwhile.
    if (costs && packCost !== storedCost) body.pack_cost_minor = packCost;
    if (preferred !== (offer?.is_preferred ?? false)) body.is_preferred = preferred;
    save.mutate(body);
  }

  return (
    <Dialog title={t(offer ? "suppliers.offer.editTitle" : "suppliers.offer.addTitle")} onClose={onClose}>
      <p>
        <bdi>{displayName(product.name, store.default_locale)}</bdi> · <span dir="ltr">{product.sku}</span>
        <br />
        <bdi>{supplier.name}</bdi>
      </p>
      <form onSubmit={submit} noValidate>
        {canResize ? (
          <Field
            label={t(`suppliers.offer.packLabel.${unit}`)}
            hint={t(`suppliers.offer.packHint.${unit}`)}
            invalid={invalid === "pack"}
          >
            {(p) => (
              <input {...p} dir="ltr" inputMode={unit === "weight" ? "decimal" : "numeric"} autoComplete="off" value={pack} onChange={(e) => setPack(e.target.value)} />
            )}
          </Field>
        ) : (
          <p>{t(`suppliers.offer.packLabel.${unit}`)}: <span dir="ltr">{pack}</span></p>
        )}
        {costs && (
          <>
            <Field
              label={t("suppliers.offer.costLabel", { currency: store.currency_code })}
              hint={t("suppliers.offer.costHint", { example: amountExample(store.currency_exponent) })}
              invalid={invalid === "cost"}
            >
              {(p) => <input {...p} dir="ltr" inputMode="decimal" autoComplete="off" value={cost} onChange={(e) => setCost(e.target.value)} />}
            </Field>
            <p aria-live="polite">
              {packSize !== null && packCost !== null &&
                t(`suppliers.offer.costPer.${unit}`, {
                  cost: formatUnitCost(unitCostMicro(packCost, packSize), unit, store, i18n.resolvedLanguage ?? "en"),
                })}
            </p>
          </>
        )}
        <Field label={t("suppliers.offer.supplierSkuLabel")}>
          {(p) => <input {...p} dir="ltr" maxLength={60} autoComplete="off" value={sku} onChange={(e) => setSku(e.target.value)} />}
        </Field>
        <Field label={t("suppliers.offer.caseLabel")} hint={t("suppliers.offer.caseHint")} invalid={refusedCase !== undefined}>
          {(p) => (
            <input
              {...p}
              dir="ltr"
              autoComplete="off"
              value={caseCode}
              onChange={(e) => setCaseCode(e.target.value)}
              // A scanner ends a code with Enter; the rest of the form may not be filled in yet.
              onKeyDown={(e) => e.key === "Enter" && e.preventDefault()}
            />
          )}
        </Field>
        <label className="check">
          <input type="checkbox" checked={preferred} disabled={!supplier.active} onChange={(e) => setPreferred(e.target.checked)} />
          {t("suppliers.offer.preferredLabel")}
        </label>
        {!supplier.active && <p className="form-note">{t("suppliers.offer.inactiveNote")}</p>}
        {(invalid || save.isError) && (
          <p role="alert" className="form-error">
            {invalid === "pack"
              ? t(`suppliers.offer.packInvalid.${unit}`)
              : invalid === "cost"
                ? t("errors.pack_cost_invalid")
                : refusedCase
                  ? t(refusedCase)
                  : apiErrorText(save.error)}
          </p>
        )}
        <div className="toolbar">
          <button type="submit" className="btn btn--primary" disabled={save.isPending}>{t("suppliers.save")}</button>
          <button type="button" className="btn" onClick={onClose}>{t("app.back")}</button>
        </div>
      </form>
    </Dialog>
  );
}
