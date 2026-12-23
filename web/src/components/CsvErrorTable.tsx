import { useTranslation } from "react-i18next";
import { errorMessage } from "../i18n";

export type CsvRowError = { line: number; column: string | null; code: string; message: string };

/** The rows of an uploaded CSV that were refused, by line number. */
export function CsvErrorTable({ errors }: { errors: CsvRowError[] }) {
  const { t } = useTranslation();
  return (
    <table className="table">
      <thead>
        <tr>
          <th>{t("import.col.line")}</th>
          <th>{t("import.col.column")}</th>
          <th>{t("import.col.message")}</th>
        </tr>
      </thead>
      <tbody>
        {errors.map((e, i) => (
          <tr key={i}>
            <td dir="ltr">{e.line}</td>
            <td dir="ltr">{e.column ?? "—"}</td>
            <td dir="auto">{errorMessage(e)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
