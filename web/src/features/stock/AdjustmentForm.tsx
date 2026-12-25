import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { useAuth } from "../../app/auth";
import { Field } from "../../components/Field";
import { alreadyRecorded } from "../../lib/alreadyRecorded";
import { apiErrorText } from "../../lib/errors";
import { adjustableTypes, type AdjustableType } from "./permissions";
import { parseQuantity, type QuantityError } from "./quantity";
import type { Balance } from "./types";
import { useAdjustment } from "./useAdjustment";

export function AdjustmentForm({ product }: { product: Balance }) {
  const { t } = useTranslation();
  const { can, me } = useAuth();
  const types = adjustableTypes(can);
  const [type, setType] = useState<AdjustableType | "">(types[0] ?? "");
  const [quantity, setQuantity] = useState("");
  const [reason, setReason] = useState("");
  const [qtyError, setQtyError] = useState<QuantityError | null>(null);
  const [reasonError, setReasonError] = useState(false);
  const [saved, setSaved] = useState<string | null>(null);
  const { send, unsure, isPending, error } = useAdjustment({
    onRecorded: ({ replayed_at }) => {
      setQuantity("");
      setReason("");
      setSaved(replayed_at ? alreadyRecorded(replayed_at, me!.store.timezone) : t("stock.adjust.saved"));
    },
  });

  if (types.length === 0) return null;
  const weight = product.unit_type === "weight";
  const current = type || types[0];

  function submit(e: FormEvent) {
    e.preventDefault();
    setSaved(null);
    const parsed = parseQuantity(quantity, product.unit_type, current);
    const cleanReason = reason.trim();
    setQtyError(parsed.ok ? null : parsed.error);
    setReasonError(cleanReason === "");
    if (!parsed.ok || cleanReason === "") return;
    send({
      product_id: product.product_id,
      movement_type: current,
      quantity_delta: parsed.delta,
      reason: cleanReason,
    });
  }

  return (
    <form onSubmit={submit} noValidate aria-label={t("stock.adjust.title")} className="adjust">
      <h3>{t("stock.adjust.title")}</h3>
      <fieldset className="plain" disabled={unsure !== null || isPending}>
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
      </fieldset>
      {!isPending && (unsure || error) && (
        <p role="alert" className="form-error">{unsure ? t("stock.adjust.unknown") : apiErrorText(error)}</p>
      )}
      {saved && <p role="status" className="form-note">{saved}</p>}
      <button type="submit" className="btn btn--primary" disabled={isPending}>
        {isPending ? t("stock.adjust.submitting") : t("stock.adjust.submit")}
      </button>
    </form>
  );
}
