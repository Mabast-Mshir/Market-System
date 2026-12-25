import { useId } from "react";
import { useTranslation } from "react-i18next";

export const KINDS = ["damaged", "expired"] as const;
/** The two kinds of waste. */
export type WasteKind = (typeof KINDS)[number];

export function KindChoice({ value, error, onChange }: { value: WasteKind | null; error?: string; onChange: (kind: WasteKind) => void }) {
  const { t } = useTranslation();
  const id = useId();
  return (
    <fieldset className="plain choice" aria-describedby={error ? `${id}-error` : undefined}>
      <legend>{t("waste.kind")}</legend>
      {KINDS.map((kind) => (
        <label key={kind} className="choice__option">
          <input type="radio" name={id} aria-invalid={error ? true : undefined} checked={value === kind} onChange={() => onChange(kind)} />
          {t(`stock.type.${kind}`)}
        </label>
      ))}
      {error && <span id={`${id}-error`} className="field__error">{error}</span>}
    </fieldset>
  );
}
