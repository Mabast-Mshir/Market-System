import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { useFocusInvalid } from "../../lib/focus";
import { amountExample, formatMajor, parseMoney } from "../../lib/format";
import { isUnknownOutcome } from "../../lib/outcome";
import { useFormKeys } from "../../lib/requestKeys";
import { useMounted } from "../../lib/useMounted";
import { sendKeyed } from "../purchasing/orderKeys";
import { MAX_PACK_COST_MINOR, MAX_PACK_SIZE } from "../purchasing/types";
import { baseUnitsText, parseBaseUnits, toAscii } from "../stock/quantity";
import { DateField } from "./DateField";
import { goodsInKeys } from "./keys";
import { dateTextOf, looksScanned, readDate } from "./lines";
import { ALWAYS, receiptKey } from "./receiptData";
import type { Corrected, CorrectionBody, Receipt, ReceiptLine } from "./types";
import { useWords } from "./words";

/** Sets a line of a finished delivery to what really came, with a reason. Only what is changed
 *  is sent. */
export function CorrectLineDialog({ receipt, line, onDone, onClose }: {
  receipt: Receipt;
  line: ReceiptLine;
  onDone: (replayedAt: string | null) => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const { me, can } = useAuth();
  const store = me!.store;
  const exponent = store.currency_exponent;
  const costs = can("costs.view");
  const words = useWords();
  const queryClient = useQueryClient();
  const keys = useFormKeys(goodsInKeys);
  const mounted = useMounted();
  const unit = line.unit_type;
  const now = line.effective;

  const [count, setCount] = useState(baseUnitsText(now.quantity, unit));
  const [date, setDate] = useState(dateTextOf(now.expiry_date));
  const [lot, setLot] = useState(now.lot_code ?? "");
  const [cost, setCost] = useState(now.pack_cost_minor === null ? "" : formatMajor(now.pack_cost_minor, exponent));
  const [pack, setPack] = useState(now.pack_size === 1 && now.pack_cost_minor === null ? "" : baseUnitsText(now.pack_size, unit));
  const [reason, setReason] = useState("");
  const [tried, setTried] = useState<object | null>(null);
  const form = useRef<HTMLFormElement>(null);
  useFocusInvalid(form, tried);

  const quantity = looksScanned(count) ? null : parseBaseUnits(count, unit);
  const day = readDate(date);
  const code = lot.trim() || null;
  const minor = cost.trim() === "" ? null : parseMoney(toAscii(cost.trim()), exponent);
  const size = pack.trim() === "" && minor === null ? now.pack_size : parseBaseUnits(pack, unit);
  const costOk = cost.trim() === "" || (minor !== null && minor <= MAX_PACK_COST_MINOR);
  const sizeOk = size !== null && size >= 1 && size <= MAX_PACK_SIZE;
  const costChanged = costs && (minor !== now.pack_cost_minor || size !== now.pack_size);

  const changes: Omit<CorrectionBody, "reason"> = {
    ...(quantity !== null && quantity !== now.quantity ? { quantity } : {}),
    ...(day !== undefined && day !== now.expiry_date ? { expiry_date: day } : {}),
    ...(code !== now.lot_code ? { lot_code: code } : {}),
    ...(costChanged ? { pack_cost_minor: minor, pack_size: size ?? undefined } : {}),
  };
  const nothing = Object.keys(changes).length === 0;
  const change = (quantity ?? now.quantity) - now.quantity;

  const save = useMutation({
    ...ALWAYS,
    mutationFn: (body: CorrectionBody) =>
      sendKeyed(keys, JSON.stringify([store.id, "correct", receipt.id, line.id, body]), (idempotency_key) =>
        apiFetch<Corrected>(`/api/goods-in/${receipt.id}/lines/${line.id}/correct`, { method: "POST", json: { ...body, idempotency_key } })),
    onSuccess: ({ receipt: after, differences, replayed_at }) => {
      for (const key of [["orders"], ["stock"], ["suggestions"]]) void queryClient.invalidateQueries({ queryKey: key });
      if (!mounted.current) return void queryClient.invalidateQueries({ queryKey: receiptKey(receipt.id) });
      queryClient.setQueryData(receiptKey(receipt.id), after);
      queryClient.setQueryData(["goods-in", "differences", receipt.id], { items: differences });
      onDone(replayed_at ?? null);
    },
    onError: (e) => {
      if (!isUnknownOutcome(e)) void queryClient.invalidateQueries({ queryKey: receiptKey(receipt.id) }); // a colleague may have been first
    },
  });
  const faults = {
    quantity: quantity === null ? t(looksScanned(count) ? "goodsIn.form.barcode" : unit === "weight" ? "goodsIn.form.kgInvalid" : "goodsIn.form.wholeInvalid") : undefined,
    date: day === undefined ? t("goodsIn.form.dateInvalid") : undefined,
    lot: code && !day ? t("goodsIn.form.lotNeedsDate") : undefined,
    cost: costs && !costOk ? t("goodsIn.form.costInvalid", { example: amountExample(exponent) }) : undefined,
    pack: costs && !sizeOk ? t("goodsIn.form.costPackInvalid") : undefined,
    reason: reason.trim() === "" ? t("errors.reason_required") : undefined,
  };
  const shown: Partial<typeof faults> = tried ? faults : {};
  function submit(e: FormEvent) {
    e.preventDefault();
    if (Object.values(faults).some(Boolean)) return setTried({});
    if (!nothing) save.mutate({ ...changes, reason: reason.trim() });
  }

  return (
    <Dialog title={t("goodsIn.correct.title", { name: words.name(line) })} onClose={onClose}>
      <form ref={form} onSubmit={submit} noValidate>
        <Field label={t(`goodsIn.correct.really.${unit}`)} hint={t("goodsIn.correct.zeroHint")} error={shown.quantity}>
          {(p) => <input {...p} data-autofocus dir="ltr" inputMode={unit === "weight" ? "decimal" : "numeric"} autoComplete="off" value={count} onFocus={(e) => e.target.select()} onChange={(e) => setCount(e.target.value)} />}
        </Field>
        <DateField value={date} error={shown.date} onChange={setDate} />
        <Field label={t("goodsIn.lot")} error={shown.lot}>
          {(p) => <input {...p} dir="auto" autoComplete="off" maxLength={60} value={lot} onChange={(e) => setLot(e.target.value)} />}
        </Field>
        {costs && (
          <div className="line-form__count">
            <Field label={t("goodsIn.form.cost")} error={shown.cost}>
              {(p) => <input {...p} dir="ltr" inputMode="decimal" autoComplete="off" value={cost} onChange={(e) => setCost(e.target.value)} />}
            </Field>
            <Field label={t(`goodsIn.form.costPack.${unit}`)} error={shown.pack}>
              {(p) => <input {...p} dir="ltr" inputMode="decimal" autoComplete="off" value={pack} onChange={(e) => setPack(e.target.value)} />}
            </Field>
          </div>
        )}
        <Field label={t("goodsIn.correct.reason")} error={shown.reason}>
          {(p) => <input {...p} dir="auto" maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} />}
        </Field>
        <div className="next-step" aria-live="polite">
          <p><strong>{t("goodsIn.correct.effect")}</strong></p>
          {nothing && <p>{t("goodsIn.correct.none")}</p>}
          {change !== 0 && (
            <p>
              {t(change > 0 ? "goodsIn.correct.stockUp" : "goodsIn.correct.stockDown", { quantity: words.amount(Math.abs(change), unit) })}{" "}
              <small className="line-note">{t("goodsIn.correct.unlessCounted")}</small>
            </p>
          )}
          {"expiry_date" in changes && <p>{t("goodsIn.posted.change", { field: t("goodsIn.expiry"), before: now.expiry_date ? words.day(now.expiry_date) : "—", after: day ? words.day(day) : "—" })}</p>}
          {"lot_code" in changes && <p>{t("goodsIn.posted.change", { field: t("goodsIn.lot"), before: now.lot_code ?? "—", after: code ?? "—" })}</p>}
          {costs && (change !== 0 || costChanged) && <p>{t("goodsIn.correct.cost")}</p>}
        </div>
        {save.isError && <p role="alert" className="form-error">{isUnknownOutcome(save.error) ? t("goodsIn.correct.maybe") : apiErrorText(save.error)}</p>}
        <div className="toolbar">
          <button type="submit" className="btn btn--primary" disabled={save.isPending || (nothing && reason.trim() !== "")}>{t("goodsIn.correct.save")}</button>
          <button type="button" className="btn" onClick={onClose}>{t("app.back")}</button>
        </div>
      </form>
    </Dialog>
  );
}
