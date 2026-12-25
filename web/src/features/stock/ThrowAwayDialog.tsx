import { useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { useFocusInvalid } from "../../lib/focus";
import { looksScanned } from "../goods-in/lines";
import { useWords } from "../goods-in/words";
import { inDigits, inWords, type Expiring } from "./expiry";
import { KindChoice, type WasteKind } from "./KindChoice";
import { baseUnitsText, parseBaseUnits } from "./quantity";
import type { Adjustment } from "./stockAdjustKey";
import { useAdjustment, type Recorded } from "./useAdjustment";

/** Throws away what is left of a batch, or less. `before` is a request that was never answered. */
export function ThrowAwayDialog({ batch, before, onRecorded, onUnsure, onSettled, onClose }: {
  batch: Expiring;
  before: Adjustment | null;
  onRecorded: (made: Recorded, body: Adjustment) => void;
  onUnsure: (sent: Adjustment) => void;
  onSettled: () => void;
  onClose: () => void;
}) {
  const { t, i18n } = useTranslation();
  const words = useWords();
  const form = useRef<HTMLFormElement>(null);
  const unit = batch.unit_type;
  const [quantity, setQuantity] = useState(baseUnitsText(before ? -before.quantity_delta : batch.quantity_remaining, unit));
  const [kind, setKind] = useState<WasteKind>((before?.movement_type as WasteKind | undefined) ?? "expired");
  const [reason, setReason] = useState(before?.reason ?? t(batch.days_left < 0 ? "waste.expiredReason" : "labels.markdown.shortDate"));
  const [tried, setTried] = useState<object | null>(null);
  /** What the server says is left, once it refused more. */
  const [left, setLeft] = useState(batch.quantity_remaining);
  const adjustment = useAdjustment({ before, onRecorded, onUnsure, onSettled });
  const { unsure, isPending, error, short } = adjustment;
  if (short !== null && short !== left) {
    setLeft(short);
    setQuantity(baseUnitsText(short, unit));
  }
  useFocusInvalid(form, tried);

  const units = looksScanned(quantity) ? null : parseBaseUnits(quantity, unit);
  const quantityOk = units !== null && units > 0 && units <= left;
  const reasonOk = reason.trim() !== "";
  function submit(e: FormEvent) {
    e.preventDefault();
    if (!unsure && !(quantityOk && reasonOk)) return setTried({});
    adjustment.send({
      product_id: batch.product_id, batch_id: batch.batch_id, movement_type: kind, quantity_delta: -units!, reason: reason.trim(),
    });
  }
  const close = () => {
    if (!isPending) onClose();
  };
  const gone = left === 0;

  return (
    <Dialog title={t("expiry.throwAwayTitle", { name: words.name(batch) })} onClose={close}>
      <p>{inWords(batch.expiry_date, i18n.resolvedLanguage ?? "en")} · <bdi dir="ltr">{inDigits(batch.expiry_date)}</bdi>{batch.lot_code && <> · {t("goodsIn.lot")} <bdi>{batch.lot_code}</bdi></>}</p>
      <form ref={form} onSubmit={submit} noValidate>
        {short !== null && !isPending && (
          <p role="alert" className="form-error">{gone ? t("expiry.nothingLeft") : t("expiry.onlyLeft", { left: words.amount(short, unit) })}</p>
        )}
        {!gone && (
          <fieldset className="plain" disabled={unsure !== null || isPending}>
            <Field
              label={t(`waste.quantity.${unit}`)}
              hint={t("expiry.leftHint", { left: words.amount(left, unit) })}
              error={tried && !quantityOk ? t("expiry.quantityInvalid", { left: words.amount(left, unit) }) : undefined}
            >
              {(p) => <input {...p} dir="ltr" inputMode={unit === "weight" ? "decimal" : "numeric"} autoComplete="off" value={quantity} onChange={(e) => setQuantity(e.target.value)} />}
            </Field>
            <KindChoice value={kind} onChange={setKind} />
            <Field label={t("waste.reason")} error={tried && !reasonOk ? t("waste.reasonNeeded") : undefined}>
              {(p) => <input {...p} dir="auto" maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} />}
            </Field>
          </fieldset>
        )}
        {unsure && !isPending && <p role="alert" className="form-error">{t("waste.unsure")}</p>}
        {!unsure && error && short === null && !isPending && <p role="alert" className="form-error">{apiErrorText(error)}</p>}
        <div className="toolbar">
          {!gone && (
            <button type="submit" className="btn btn--primary btn--tall" disabled={isPending}>
              {t(isPending ? "waste.recording" : unsure ? "waste.sendAgain" : "expiry.throwAway")}
            </button>
          )}
          <button type="button" className="btn btn--tall" disabled={isPending} onClick={close}>{t(gone || unsure ? "app.close" : "app.back")}</button>
        </div>
      </form>
    </Dialog>
  );
}
