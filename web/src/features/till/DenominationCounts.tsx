import { useTranslation } from "react-i18next";
import { Field } from "../../components/Field";
import { formatMajor } from "../../lib/format";
import { countsTotal } from "./counts";
import { useTillMoney, useTillSession } from "./useTillSession";

/** One count input per configured denomination, with the running total. */
export function DenominationCounts({ denominations, counts, onChange }: {
  denominations: number[];
  counts: Record<number, string>;
  onChange: (counts: Record<number, string>) => void;
}) {
  const { t } = useTranslation();
  const { device } = useTillSession();
  const money = useTillMoney();
  const total = countsTotal(denominations, counts);
  return (
    <div className="till-counts">
      {[...denominations].sort((a, b) => b - a).map((d) => (
        <Field key={d} label={t("till.open.count", { denomination: formatMajor(d, device.store.currency_exponent) })}>
          {(p) => (
            <input {...p} inputMode="numeric" autoComplete="off" dir="ltr" maxLength={6} value={counts[d] ?? ""}
              onChange={(e) => onChange({ ...counts, [d]: e.target.value.replace(/[^0-9]/g, "").slice(0, 6) })} />
          )}
        </Field>
      ))}
      <p className="till-counts__total">
        {t("till.open.total")}: <strong data-testid="count-total" dir="ltr">{total === null ? "—" : money(total)}</strong>
      </p>
    </div>
  );
}
