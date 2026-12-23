import { Field } from "./Field";

/** A CSV file input. Picking the same file again calls `onPick` again. */
export function CsvUpload({ label, disabled, onPick }: {
  label: string;
  disabled?: boolean;
  onPick: (file: File | null) => void;
}) {
  return (
    <Field label={label}>
      {(p) => (
        <input
          {...p}
          type="file"
          accept=".csv,text/csv"
          disabled={disabled}
          onChange={(e) => {
            const file = e.currentTarget.files?.[0] ?? null;
            e.currentTarget.value = ""; // so picking the same file again fires onChange
            onPick(file);
          }}
        />
      )}
    </Field>
  );
}
