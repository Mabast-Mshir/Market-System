import { useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { ApiError } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { useAuth } from "../../app/auth";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { useFocusInvalid } from "../../lib/focus";
import { looksScanned } from "../goods-in/lines";
import { useWords } from "../goods-in/words";
import { inDigits, inWords, isDated, leftOf, type Goods } from "./expiry";
import { MAX_DELTA } from "./permissions";
import { baseUnitsText, parseBaseUnits } from "./quantity";
import type { Adjustment } from "./stockAdjustKey";
import { useAdjustment, type Recorded } from "./useAdjustment";
import { NO_WHY, reasonOf, WasteReason, whyOf, type Why } from "./WasteReason";

/** Throws away what is left of a batch, or less; or goods without a known date, which have to be
 *  looked at first, so their number is not filled in. `before` is a request that was never answered. */
export function ThrowAwayDialog({ batch, before, onRecorded, onUnsure, onSettled, onClose }: {
  batch: Goods;
  before: Adjustment | null;
  onRecorded: (made: Recorded, body: Adjustment) => void;
  onUnsure: (sent: Adjustment) => void;
  onSettled: () => void;
  onClose: () => void;
}) {
  const { t, i18n } = useTranslation();
  const store = useAuth().me!.store;
  const words = useWords();
  const form = useRef<HTMLFormElement>(null);
  const unit = batch.unit_type;
  const dated = isDated(batch) ? batch : null;
  const [quantity, setQuantity] = useState(before ? baseUnitsText(-before.quantity_delta, unit) : dated ? baseUnitsText(dated.quantity_remaining, unit) : "");
  const [why, setWhy] = useState<Why>(before ? whyOf(before, store) : { ...NO_WHY, kind: "expired" });
  const [tried, setTried] = useState<object | null>(null);
  /** What the server says is left, once it refused more. */
  const [left, setLeft] = useState(leftOf(batch));
  const adjustment = useAdjustment({ before, onRecorded, onUnsure, onSettled });
  const { unsure, isPending, error, short } = adjustment;
  if (short !== null && short !== left) {
    setLeft(short);
    setQuantity(baseUnitsText(short, unit));
  }
  useFocusInvalid(form, tried);

  const units = looksScanned(quantity) ? null : parseBaseUnits(quantity, unit);
  const quantityOk = units !== null && units > 0 && units <= (left ?? MAX_DELTA);
  const reason = reasonOf(why, store, dated !== null && dated.days_left >= 0);
  function submit(e: FormEvent) {
    e.preventDefault();
    if (!unsure && (!quantityOk || reason === "")) return setTried({});
    adjustment.send({
      product_id: batch.product_id, ...(dated ? { batch_id: dated.batch_id } : { undated: true }), movement_type: why.kind!, quantity_delta: -units!, reason,
    });
  }
  const close = () => {
    if (!isPending) onClose();
  };
  const gone = left === 0;

  return (
    <Dialog title={t("expiry.throwAwayTitle", { name: words.name(batch) })} onClose={close}>
      {dated
        ? <p>{inWords(dated.expiry_date, i18n.resolvedLanguage ?? "en")} · <bdi dir="ltr">{inDigits(dated.expiry_date)}</bdi>{dated.lot_code && <> · {t("goodsIn.lot")} <bdi>{dated.lot_code}</bdi></>}</p>
        : <p>{t("expiry.undatedCheck")}</p>}
      <form ref={form} onSubmit={submit} noValidate>
        {short !== null && !isPending && (
          <p role="alert" className="form-error">{gone ? t("expiry.nothingLeft") : t("expiry.onlyLeft", { left: words.amount(short, unit) })}</p>
        )}
        {!gone && (
          <fieldset className="plain" disabled={unsure !== null || isPending}>
            <Field
              label={t(`waste.quantity.${unit}`)}
              hint={left === null ? undefined : t(dated ? "expiry.leftHint" : "expiry.undatedLeft", { left: words.amount(left, unit) })}
              error={!tried || quantityOk ? undefined : left === null ? t(`supplierReturns.quantityInvalid.${unit}`) : t("expiry.quantityInvalid", { left: words.amount(left, unit) })}
            >
              {(p) => <input {...p} dir="ltr" inputMode={unit === "weight" ? "decimal" : "numeric"} autoComplete="off" value={quantity} onChange={(e) => setQuantity(e.target.value)} />}
            </Field>
            <WasteReason value={why} tried={tried !== null} onChange={setWhy} />
          </fieldset>
        )}
        {unsure && !isPending && <p role="alert" className="form-error">{t("waste.unsure")}</p>}
        {!unsure && error && short === null && !isPending && <p role="alert" className="form-error">{error instanceof ApiError && error.code === "batch_short" ? t("expiry.undatedShort") : apiErrorText(error)}</p>}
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
