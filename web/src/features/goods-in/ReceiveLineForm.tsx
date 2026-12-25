import { useEffect, useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { useAuth } from "../../app/auth";
import { Field } from "../../components/Field";
import { useFocusInvalid } from "../../lib/focus";
import { amountExample, formatMajor } from "../../lib/format";
import type { LineValues } from "../../lib/pendingLines";
import type { OrderLine } from "../purchasing/types";
import { businessDayAt } from "../reports/storeTime";
import { baseUnitsText, parseBaseUnits } from "../stock/quantity";
import { DateField } from "./DateField";
import { asDamaged, bigChange, doubtOf, NO_DATE, readForm, type Known, type LineForm } from "./lines";
import { useSupply } from "./receiptData";
import type { ReceiptLine } from "./types";
import { useWords } from "./words";

/** One product of a delivery: how much came, its date, what is damaged and, for some, its cost. */
export function ReceiveLineForm({ form, onForm, stored, supplierId, orderLine, ordered, missing, onSave, onClose }: {
  form: LineForm;
  /** Changes only what is given: several fields may change at once. */
  onForm: (change: (form: LineForm) => LineForm) => void;
  /** The line as the server has it, if it is changed. */
  stored: ReceiptLine | null;
  supplierId: string;
  orderLine: OrderLine | null;
  /** Whether the delivery is for an order that is known here. */
  ordered: boolean;
  /** What the order still waits for without this line, in base units. */
  missing: number;
  onSave: (values: LineValues) => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const { me, can } = useAuth();
  const store = me!.store;
  const exponent = store.currency_exponent;
  const costs = can("costs.view");
  const words = useWords();
  const { product } = form;
  const unit = product.unit_type;
  const supply = useSupply(product.id);
  const offer = supply.data?.suppliers?.find((s) => s.supplier_id === supplierId);
  const priced = [orderLine, offer].find((p) => p && p.pack_cost_minor !== null);
  const known: Known = {
    pack: orderLine?.pack_size ?? offer?.pack_size ?? (stored && stored.pack_size > 1 ? stored.pack_size : null),
    track: product.track_expiry ?? supply.data?.tracks_expiry ?? null,
    cost: priced ? { pack: priced.pack_size, minor: priced.pack_cost_minor! } : null,
  };
  const read = readForm(form, known, exponent);
  const today = businessDayAt(new Date(), store.timezone, store.business_day_cutoff ?? "04:00");
  const doubt = read.quantity === 0 ? null : doubtOf(read.date, today);

  const [tried, setTried] = useState<object | null>(null);
  const [sure, setSure] = useState<string | null>(null);
  const box = useRef<HTMLFormElement>(null);
  const first = useRef<HTMLInputElement>(null);
  useFocusInvalid(box, tried);
  useEffect(() => {
    first.current?.focus();
    first.current?.select();
  }, []);

  const error = (field: keyof typeof read.errors): string | undefined => {
    const what = tried ? read.errors[field] : undefined;
    if (!what) return undefined;
    const key = { count: "countInvalid", whole: "wholeInvalid", kg: "kgInvalid", barcode: "barcode", pack: "packInvalid", dateNeeded: "dateNeeded", dateInvalid: "dateInvalid", lot: "lotNeedsDate", cost: "costInvalid", costPack: "costPackInvalid" }[what];
    return t(`goodsIn.form.${key}`, { example: amountExample(exponent) });
  };
  const edit = (change: Partial<LineForm>) => {
    setTried(null);
    onForm((now) => ({ ...now, ...change }));
  };
  function submit(e: FormEvent) {
    e.preventDefault();
    if (!read.values || doubt === "expired") return setTried({});
    if (doubt && sure !== read.date) {
      setTried({});
      return setSure(read.date!);
    }
    onSave(read.values);
  }

  const packs = read.unit === "packs";
  const number = (value: string, change: (text: string) => void, whole: boolean) => ({
    dir: "ltr", inputMode: whole ? "numeric" : "decimal", autoComplete: "off", value,
    onChange: (e: { target: { value: string } }) => change(e.target.value),
  }) as const;

  const showDate = known.track === true || form.date !== null;
  // The cost the line has now, else the one it will get.
  const now = stored ? (stored.pack_cost_minor === null ? null : { pack: stored.pack_size, minor: stored.pack_cost_minor }) : known.cost;
  // Unknown stays empty: the cost of a case must not become that of a piece.
  const costPack = stored && (stored.pack_size > 1 || stored.cost_source) ? stored.pack_size : (known.pack ?? (form.pack ? parseBaseUnits(form.pack, unit) : null));
  const costForm = form.cost ?? {
    cost: now ? formatMajor(now.minor, exponent) : "",
    pack: costPack === null ? "" : baseUnitsText(costPack, unit),
  };
  const typed = form.cost && read.values?.pack_cost_minor != null ? { pack: read.values.pack_size!, minor: read.values.pack_cost_minor } : null;
  const before = known.cost ?? now;
  const change = typed && before ? bigChange(typed, before) : null;

  return (
    <form ref={box} className="line-form" onSubmit={submit} noValidate aria-label={words.name(product)}>
      <h2><bdi>{words.name(product)}</bdi></h2>
      {form.memory.length > 0 && <p className="line-note line-note--warn">{t("scanBox.memory")}</p>}
      {ordered && !orderLine && <p className="line-note line-note--warn">{t("goodsIn.extraNote")}</p>}
      {orderLine && missing > 0 && (
        <button
          type="button"
          className="btn"
          onClick={() => {
            const whole = unit === "each" && orderLine.pack_size > 1 && missing % orderLine.pack_size === 0;
            edit(whole
              ? { unit: "packs", typedIn: false, pack: String(orderLine.pack_size), count: String(missing / orderLine.pack_size) }
              : { unit: "base", typedIn: false, count: baseUnitsText(missing, unit) });
            first.current?.focus();
          }}
        >
          {t("goodsIn.form.all", { quantity: words.packed(missing, orderLine.pack_size, unit) })}
        </button>
      )}
      {unit === "each" && (
        <fieldset className="plain choice">
          <legend>{t("goodsIn.form.countIn")}</legend>
          {(["packs", "base"] as const).map((u) => (
            <label key={u} className="choice__option">
              <input type="radio" name="count-in" checked={read.unit === u} onChange={() => edit({ unit: u, typedIn: false })} />
              {t(u === "packs" ? "goodsIn.form.packs" : "goodsIn.form.pieces")}
            </label>
          ))}
        </fieldset>
      )}
      <div className="line-form__count">
        <Field label={t(unit === "weight" ? "goodsIn.form.kg" : packs ? "goodsIn.form.packsCount" : "goodsIn.form.piecesCount")} error={error("count")}>
          {(p) => (
            <input {...p} ref={first} {...number(form.count, (count) => edit({
              count,
              // The unit must not change under what is typed, when the product's pack becomes known.
              ...(count === "" ? (form.typedIn ? { unit: null, typedIn: false } : {}) : form.unit === null ? { unit: read.unit, typedIn: true } : {}),
            }), unit === "each")} />
          )}
        </Field>
        {packs && (
          <Field label={t("goodsIn.form.packSize")} error={error("pack")}>
            {(p) => <input {...p} {...number(form.pack ?? String(known.pack ?? ""), (pack) => edit({ pack }), true)} />}
          </Field>
        )}
      </div>
      {packs && read.quantity !== null && read.quantity > 0 && (
        <p className="line-form__total">{t("goodsIn.form.equals", { quantity: words.amount(read.quantity, unit) })}</p>
      )}
      {orderLine && read.quantity !== null && read.quantity > Math.max(missing, 0) && (
        <p className="line-note line-note--warn">{t("goodsIn.moreThanOrdered", { quantity: words.amount(read.quantity - Math.max(missing, 0), unit) })}</p>
      )}

      {showDate && (
        <DateField value={form.date ?? NO_DATE} error={error("date")} onChange={(part) => {
          setTried(null);
          onForm((now) => ({ ...now, date: { ...(now.date ?? NO_DATE), ...part } }));
        }} />
      )}
      {doubt === "expired" && (tried || read.date !== null) && (
        <div role="alert" className="next-step">
          <p className="form-error">{t("goodsIn.form.expired", { date: words.day(read.date!) })}</p>
          <button type="button" className="btn btn--primary" disabled={!read.values} onClick={() => read.values && onSave(asDamaged(read.values))}>
            {t("goodsIn.form.asDamaged")}
          </button>
        </div>
      )}
      {(doubt === "soon" || doubt === "far") && (
        <p role="status" className="line-note line-note--warn">{t(doubt === "soon" ? "goodsIn.form.dateSoon" : "goodsIn.form.dateFar", { date: words.day(read.date!) })}</p>
      )}
      {showDate && read.date && (
        <Field label={t("goodsIn.lot")} error={error("lot")}>
          {(p) => <input {...p} dir="auto" autoComplete="off" maxLength={60} value={form.lot} onChange={(e) => edit({ lot: e.target.value })} />}
        </Field>
      )}
      {form.damaged !== null && (
        <Field label={t(`goodsIn.form.damaged.${unit}`)} error={error("damaged")}>
          {(p) => <input {...p} {...number(form.damaged!, (damaged) => edit({ damaged }), unit === "each")} />}
        </Field>
      )}
      {(form.damaged === null || !showDate) && (
        <div className="row-actions line-form__more">
          {form.damaged === null && <button type="button" className="btn" onClick={() => edit({ damaged: "" })}>{t("goodsIn.form.addDamaged")}</button>}
          {!showDate && <button type="button" className="btn" onClick={() => edit({ date: NO_DATE })}>{t("goodsIn.form.addDate")}</button>}
        </div>
      )}

      {costs && (
        <div className="line-form__count">
          <Field label={t("goodsIn.form.cost")} error={error("cost")}>
            {(p) => <input {...p} {...number(costForm.cost, (cost) => edit({ cost: { ...costForm, cost } }), exponent === 0)} />}
          </Field>
          <Field label={t(`goodsIn.form.costPack.${unit}`)} error={error("costPack")}>
            {(p) => <input {...p} {...number(costForm.pack, (pack) => edit({ cost: { ...costForm, pack } }), unit === "each")} />}
          </Field>
        </div>
      )}
      {costs && !form.cost && <p className="form-note line-form__hint">{t("goodsIn.form.costHint")}</p>}
      {change !== null && <CostChange change={change} before={before!} typedPack={typed!.pack} unit={unit} />}

      <div className="toolbar line-form__end">
        <button type="submit" className="btn btn--primary">{t(doubt && doubt !== "expired" && sure === read.date ? "goodsIn.form.saveDate" : "goodsIn.form.save")}</button>
        <button type="button" className="btn" onClick={onClose}>{t("goodsIn.form.close")}</button>
      </div>
    </form>
  );
}

/** "20% more than before ($6.00)". */
export function CostChange({ change, before, typedPack, unit }: {
  change: number;
  before: { pack: number; minor: number };
  typedPack: number;
  unit: "each" | "weight";
}) {
  const { t } = useTranslation();
  const words = useWords();
  const was = before.pack === typedPack
    ? words.money(before.minor)
    : t("goodsIn.costPer", { cost: words.money(before.minor), size: words.amount(before.pack, unit) });
  return (
    <p role="status" className="line-note line-note--warn">
      {t(change > 0 ? "goodsIn.costUp" : "goodsIn.costDown", { percent: words.percent(Math.abs(change)), before: was })}
    </p>
  );
}
