import { useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Field } from "../../components/Field";
import { useFocusInvalid } from "../../lib/focus";
import { useWords } from "../goods-in/words";
import { AREAS, readCount, type CountForm, type InArea } from "./entries";
import type { Area } from "../../lib/pendingLines";

/** How many there are of one product, here. What is already counted of it is shown, and the clerk
 *  says whether this is more of it or takes its place. */
export function EntryForm({ form, onForm, areas, asking, unasked, onSave, onClose }: {
  form: CountForm;
  onForm: (change: (now: CountForm) => CountForm) => void;
  areas: Record<Area, InArea>;
  /** It is being asked what others counted of it. */
  asking: boolean;
  /** That could not be asked. */
  unasked: boolean;
  onSave: (units: number, replace: boolean) => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const words = useWords();
  const add = useRef<HTMLButtonElement>(null);
  const body = useRef<HTMLFormElement>(null);
  const [tried, setTried] = useState<object | null>(null);
  useFocusInvalid(body, tried);
  const { product, area } = form;
  const unit = product.unit_type;
  const read = readCount(form);
  const here = areas[area];
  const some = here.entries.length > 0;
  const other = AREAS.find((a) => a !== area)!;
  const amount = (n: number) => words.amount(n, unit);
  /** On the buttons, which stand below the full words. */
  const short = unit === "each" ? words.number(here.units) : amount(here.units);

  function save(replace: boolean) {
    if (typeof read === "string") return setTried({});
    onSave(read, replace);
  }
  function submit(e: FormEvent) {
    e.preventDefault();
    if (asking) return;
    // Enter does not decide between "add" and "replace".
    if (some && typeof read === "number") return add.current?.focus();
    save(false);
  }

  return (
    <form ref={body} className="line-form" onSubmit={submit} noValidate aria-label={words.name(product)}>
      <h2><bdi>{words.name(product)}</bdi></h2>
      <p className="line-form__hint"><strong>{t(`counts.at.${area}`)}</strong></p>
      {form.was !== null && <p className="form-note">{t("counts.was", { quantity: amount(form.was) })}</p>}
      {form.memory.length > 0 && <p className="line-note line-note--warn">{t("scanBox.memory")}</p>}
      <div role="status">
        {asking && <p className="form-note">{t("counts.asking")}</p>}
        {unasked && <p className="line-note line-note--warn">{t("counts.unasked")}</p>}
      </div>
      <Field label={t(`counts.howMany.${unit}`)} error={tried && typeof read === "string" ? t(`counts.fault.${read}`) : undefined}>
        {(p) => (
          <input
            {...p}
            dir="ltr"
            autoFocus
            autoComplete="off"
            className="count-input"
            inputMode={unit === "weight" ? "decimal" : "numeric"}
            value={form.count}
            onChange={(e) => {
              const count = e.target.value;
              setTried(null);
              onForm((f) => ({ ...f, count, counted: false, when: null }));
            }}
          />
        )}
      </Field>
      <div role="status">
        {areas[other].entries.length > 0 && <p className="form-note">{t(`counts.otherArea.${other}`, { quantity: amount(areas[other].units) })}</p>}
        {some && (
          <p className="count-sofar">
            {t("counts.soFar", { quantity: amount(here.units) })}
            <small className="line-note">{here.entries.map((e) => t("counts.byWhom", { name: `\u2068${e.mine ? t("counts.you") : (e.by ?? "—")}\u2069`, quantity: amount(e.quantity) })).join(" · ")}</small>
          </p>
        )}
      </div>
      {some ? (
        <fieldset className="plain">
          <legend>{t("counts.addOrReplace", { quantity: amount(here.units) })}</legend>
          <div className="row-actions">
            <button ref={add} type="button" className={form.again ? "btn btn--tall" : "btn btn--primary btn--tall"} disabled={asking} onClick={() => save(false)}>{t("counts.addTo", { quantity: short })}</button>
            <button type="button" className={form.again ? "btn btn--primary btn--tall" : "btn btn--tall"} disabled={asking} onClick={() => save(true)}>{t("counts.replace", { quantity: short })}</button>
          </div>
        </fieldset>
      ) : (
        <button type="submit" className="btn btn--primary btn--tall" disabled={asking}>{t("counts.save")}</button>
      )}
      <p className="line-form__end"><button type="button" className="btn" onClick={onClose}>{t("goodsIn.form.close")}</button></p>
    </form>
  );
}
