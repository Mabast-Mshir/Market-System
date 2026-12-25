import { useId, useRef } from "react";
import { useTranslation } from "react-i18next";
import { toAscii } from "../stock/quantity";
import type { DateText } from "./lines";

const PARTS = [["d", "day", 2], ["m", "month", 2], ["y", "year", 4]] as const;

/** A date in three large boxes, as it is printed on a pack. The next box follows by itself. */
export function DateField({ value, error, onChange }: { value: DateText; error?: string; onChange: (change: Partial<DateText>) => void }) {
  const { t } = useTranslation();
  const id = useId();
  const boxes = useRef<(HTMLInputElement | null)[]>([]);
  return (
    <fieldset className="plain date-field" data-date-field="">
      <legend>{t("goodsIn.form.date")}</legend>
      <div className="date-field__boxes" dir="ltr">
        {PARTS.map(([part, name, size], i) => (
          <label key={part}>
            <span>{t(`goodsIn.form.${name}`)}</span>
            <input
              ref={(el) => void (boxes.current[i] = el)}
              className={`cell-input date-field__${part}`}
              inputMode="numeric"
              autoComplete="off"
              maxLength={size}
              aria-invalid={error ? true : undefined}
              aria-describedby={error ? id : undefined}
              value={value[part]}
              onFocus={(e) => e.target.select()}
              onKeyDown={(e) => {
                if (e.key === "Backspace" && value[part] === "" && i > 0) boxes.current[i - 1]?.focus();
              }}
              onChange={(e) => {
                const digits = toAscii(e.target.value).replace(/\D/g, "");
                onChange({ [part]: digits });
                if (digits.length === size && value[part].length < size) boxes.current[i + 1]?.focus();
              }}
            />
          </label>
        ))}
      </div>
      {error && <span id={id} className="field__error">{error}</span>}
    </fieldset>
  );
}
