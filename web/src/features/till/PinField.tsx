import type { KeyboardEvent } from "react";
import { useTranslation } from "react-i18next";
import { Field } from "../../components/Field";

export const PIN_PATTERN = /^[0-9]{4,8}$/;
const MAX_PIN = 8;

/** A large numeric keypad: by mouse, touch or keyboard (digit keys type, Backspace deletes). */
export function Keypad({ onDigit, onBackspace, onClear }: { onDigit: (d: string) => void; onBackspace: () => void; onClear: () => void }) {
  const { t } = useTranslation();
  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (/^[0-9]$/.test(e.key)) {
      e.preventDefault();
      onDigit(e.key);
    } else if (e.key === "Backspace") {
      e.preventDefault();
      onBackspace();
    }
  }
  // Keeping focus where it is (the PIN input) lets keyboard typing continue after a tap.
  const keep = (e: { preventDefault: () => void }) => e.preventDefault();
  const digit = (d: string) => (
    <button key={d} type="button" className="keypad__key" aria-label={t("till.keypad.digit", { n: d })}
      onMouseDown={keep} onClick={() => onDigit(d)}>
      <span aria-hidden="true">{d}</span>
    </button>
  );
  return (
    <div role="group" aria-label={t("till.keypad.label")} className="keypad" dir="ltr" onKeyDown={onKeyDown}>
      {["1", "2", "3", "4", "5", "6", "7", "8", "9"].map(digit)}
      <button type="button" className="keypad__key keypad__key--aux" aria-label={t("till.keypad.clear")} onMouseDown={keep} onClick={onClear}>
        <span aria-hidden="true">C</span>
      </button>
      {digit("0")}
      <button type="button" className="keypad__key keypad__key--aux" aria-label={t("till.keypad.delete")} onMouseDown={keep} onClick={onBackspace}>
        <span aria-hidden="true">⌫</span>
      </button>
    </div>
  );
}

/**
 * A PIN input (and optionally the keypad). The value belongs to the parent's state only: this
 * is a numeric, non-autocompleting password field, so the browser neither stores nor shows it.
 */
export function PinField({ label, value, onChange, keypad = false, autoFocus = false }: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  keypad?: boolean;
  autoFocus?: boolean;
}) {
  return (
    <>
      <Field label={label}>
        {(p) => (
          <input {...p} {...(autoFocus ? { "data-autofocus": true } : {})} type="password" inputMode="numeric"
            autoComplete="off" dir="ltr" maxLength={MAX_PIN} value={value}
            onChange={(e) => onChange(e.target.value.replace(/[^0-9]/g, "").slice(0, MAX_PIN))} />
        )}
      </Field>
      {keypad && (
        <Keypad
          onDigit={(d) => onChange((value + d).slice(0, MAX_PIN))}
          onBackspace={() => onChange(value.slice(0, -1))}
          onClear={() => onChange("")}
        />
      )}
    </>
  );
}
