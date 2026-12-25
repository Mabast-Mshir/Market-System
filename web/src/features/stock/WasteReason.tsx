import i18next from "i18next";
import { useId, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import type { Store } from "../../app/auth";
import { Field } from "../../components/Field";
import { usableLocale } from "../till/Receipt";
import type { Adjustment } from "./stockAdjustKey";

const KINDS = ["damaged", "expired"] as const;
/** The two kinds of waste: the type of the stock movement. */
export type WasteKind = (typeof KINDS)[number];
const CAUSES = ["broken", "leaking", "torn", "warm", "other"] as const;
type Cause = (typeof CAUSES)[number];
/** What happened to the goods, as it is chosen; `text` is for the cause "other". */
export type Why = { kind: WasteKind | null; cause: Cause | null; text: string };
export const NO_WHY: Why = { kind: null, cause: null, text: "" };

/** Everyone who reads the movements later reads the reason, so it is stored in the shop's language. */
const shopWords = (store: Store) => i18next.getFixedT(usableLocale(store.default_locale));

/** The reason to store; empty while something is missing. `early`: expired, but not past the date yet. */
export function reasonOf({ kind, cause, text }: Why, store: Store, early = false): string {
  if (kind === "expired") return shopWords(store)(early ? "labels.markdown.shortDate" : "waste.expiredReason");
  if (kind === null || cause === null) return "";
  return cause === "other" ? text.trim() : shopWords(store)(`waste.cause.${cause}`);
}

/** The other way round, for a request that was sent before. */
export function whyOf({ movement_type, reason }: Adjustment, store: Store): Why {
  if (movement_type === "expired") return { ...NO_WHY, kind: "expired" };
  const cause = CAUSES.find((c) => c !== "other" && shopWords(store)(`waste.cause.${c}`) === reason);
  return cause ? { kind: "damaged", cause, text: "" } : { kind: "damaged", cause: "other", text: reason };
}

function Choice<T extends string>({ legend, options, value, error, label, onChange }: {
  legend: string;
  options: readonly T[];
  value: T | null;
  error?: string;
  label: (option: T) => ReactNode;
  onChange: (option: T) => void;
}) {
  const id = useId();
  return (
    <fieldset className="plain choice" aria-describedby={error ? `${id}-error` : undefined}>
      <legend>{legend}</legend>
      {options.map((option) => (
        <label key={option} className="choice__option">
          <input type="radio" name={id} aria-invalid={error ? true : undefined} checked={value === option} onChange={() => onChange(option)} />
          {label(option)}
        </label>
      ))}
      {error && <span id={`${id}-error`} className="field__error">{error}</span>}
    </fieldset>
  );
}

/** Damaged or expired, and for damaged goods what is wrong with them: mostly one tap each. */
export function WasteReason({ value, tried, onChange }: { value: Why; tried: boolean; onChange: (why: Why) => void }) {
  const { t } = useTranslation();
  const { kind, cause, text } = value;
  return (
    <>
      <Choice
        legend={t("waste.kind")}
        options={KINDS}
        value={kind}
        error={tried && kind === null ? t("waste.kindNeeded") : undefined}
        label={(k) => t(`stock.type.${k}`)}
        onChange={(k) => onChange({ ...value, kind: k })}
      />
      {kind === "damaged" && (
        <Choice
          legend={t("waste.reason")}
          options={CAUSES}
          value={cause}
          error={tried && cause === null ? t("waste.kindNeeded") : undefined}
          label={(c) => t(`waste.cause.${c}`)}
          onChange={(c) => onChange({ ...value, cause: c })}
        />
      )}
      {kind === "damaged" && cause === "other" && (
        <Field label={t("waste.otherReason")} hint={t("waste.reasonHint")} error={tried && text.trim() === "" ? t("waste.reasonNeeded") : undefined}>
          {(p) => <input {...p} dir="auto" autoComplete="off" maxLength={500} value={text} onChange={(e) => onChange({ ...value, text: e.target.value })} />}
        </Field>
      )}
    </>
  );
}
