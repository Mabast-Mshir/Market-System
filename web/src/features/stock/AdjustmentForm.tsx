import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch } from "../../api/client";
import type { components } from "../../api/schema";
import { useAuth } from "../../app/auth";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { isUnknownOutcome } from "../till/useScanQueue";
import { adjustableTypes, type AdjustableType } from "./permissions";
import { parseQuantity, type QuantityError } from "./quantity";
import { dropStockAdjustKey, markStockAdjustUnknown, stockAdjustKey } from "./stockAdjustKey";
import type { Balance } from "./types";

type Adjustment = Omit<components["schemas"]["AdjustmentBody"], "idempotency_key">;

const signature = (a: Adjustment) =>
  JSON.stringify([a.product_id, a.movement_type, a.quantity_delta, a.reason]);

export function AdjustmentForm({ product }: { product: Balance }) {
  const { t } = useTranslation();
  const { can } = useAuth();
  const qc = useQueryClient();
  const types = adjustableTypes(can);
  const [type, setType] = useState<AdjustableType | "">(types[0] ?? "");
  const [quantity, setQuantity] = useState("");
  const [reason, setReason] = useState("");
  const [qtyError, setQtyError] = useState<QuantityError | null>(null);
  const [reasonError, setReasonError] = useState(false);
  const [saved, setSaved] = useState(false);

  const mutation = useMutation({
    mutationFn: (body: Adjustment) =>
      apiFetch("/api/stock/adjustments", {
        method: "POST",
        json: { ...body, idempotency_key: stockAdjustKey(signature(body)) },
      }),
    onError: (error, body) => {
      if (isUnknownOutcome(error)) markStockAdjustUnknown(signature(body)); // sent again, it reuses the key
      else dropStockAdjustKey(signature(body));
    },
    onSuccess: (_, body) => {
      dropStockAdjustKey(signature(body));
      setQuantity("");
      setReason("");
      setSaved(true);
      void qc.invalidateQueries({ queryKey: ["stock"] });
    },
  });

  if (types.length === 0) return null;
  const weight = product.unit_type === "weight";
  const current = type || types[0];

  function submit(e: FormEvent) {
    e.preventDefault();
    setSaved(false);
    const parsed = parseQuantity(quantity, product.unit_type, current);
    const cleanReason = reason.trim();
    setQtyError(parsed.ok ? null : parsed.error);
    setReasonError(cleanReason === "");
    if (!parsed.ok || cleanReason === "") return;
    mutation.mutate({
      product_id: product.product_id,
      movement_type: current,
      quantity_delta: parsed.delta,
      reason: cleanReason,
    });
  }

  return (
    <form onSubmit={submit} noValidate aria-label={t("stock.adjust.title")} className="adjust">
      <h3>{t("stock.adjust.title")}</h3>
      <Field label={t("stock.adjust.type")}>
        {(p) => (
          <select {...p} value={current} onChange={(e) => setType(e.target.value as AdjustableType)}>
            {types.map((ty) => (
              <option key={ty} value={ty}>{t(`stock.type.${ty}`)}</option>
            ))}
          </select>
        )}
      </Field>
      <Field
        label={t(weight ? "stock.adjust.quantityKg" : "stock.adjust.quantity")}
        hint={current === "count_correction" ? t("stock.adjust.signedHint") : undefined}
        error={qtyError ? t(`stock.adjust.qtyError.${qtyError}`) : undefined}
      >
        {(p) => (
          <input
            {...p}
            dir="ltr"
            inputMode="decimal"
            autoComplete="off"
            value={quantity}
            onChange={(e) => setQuantity(e.target.value)}
          />
        )}
      </Field>
      <Field label={t("stock.adjust.reason")} error={reasonError ? t("errors.reason_required") : undefined}>
        {(p) => <input {...p} dir="auto" maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} />}
      </Field>
      {mutation.isError && (
        <p role="alert" className="form-error">
          {isUnknownOutcome(mutation.error) ? t("stock.adjust.unknown") : apiErrorText(mutation.error)}
        </p>
      )}
      {saved && <p role="status" className="form-note">{t("stock.adjust.saved")}</p>}
      <button type="submit" className="btn btn--primary" disabled={mutation.isPending}>
        {mutation.isPending ? t("stock.adjust.submitting") : t("stock.adjust.submit")}
      </button>
    </form>
  );
}
