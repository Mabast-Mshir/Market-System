import { useId, type ReactNode } from "react";

type ControlProps = { id: string; "aria-invalid"?: true; "aria-describedby"?: string };

/**
 * Label + control (+ hint / error text) wired together for accessibility. The control is
 * rendered by the caller so any input, select or textarea can use it:
 *   <Field label="SKU">{(p) => <input {...p} value=... />}</Field>
 */
export function Field({
  label,
  hint,
  error,
  invalid,
  children,
}: {
  label: string;
  hint?: string;
  error?: string;
  invalid?: boolean;
  children: (props: ControlProps) => ReactNode;
}) {
  const id = useId();
  const noteId = `${id}-note`;
  const isInvalid = invalid ?? Boolean(error);
  const note = error ?? hint;
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      {children({
        id,
        ...(isInvalid ? { "aria-invalid": true as const } : {}),
        ...(note ? { "aria-describedby": noteId } : {}),
      })}
      {note && (
        <span id={noteId} className={error ? "field__error" : "field__hint"}>
          {note}
        </span>
      )}
    </div>
  );
}
