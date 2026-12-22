import { useTranslation } from "react-i18next";
import type { Shift } from "./api";
import { useTillMoney } from "./useTillSession";

/** The printable shift slip: hidden on screen, the only thing printed (80 mm roll). */
export function ShiftSlip({ shift, till, cashier, timezone }: {
  shift: Shift;
  till: { code: string; name: string };
  cashier: string;
  timezone?: string;
}) {
  const { t, i18n } = useTranslation();
  const money = useTillMoney();
  const time = (iso: string | null) =>
    iso ? new Intl.DateTimeFormat(i18n.language, { dateStyle: "short", timeStyle: "short", timeZone: timezone }).format(new Date(iso)) : "—";
  const rows: [string, string][] = [
    [t("till.slip.till"), `${till.code} ${till.name}`],
    [t("till.slip.cashier"), cashier],
    [t("till.slip.opened"), time(shift.opened_at)],
    [t("till.slip.closed"), time(shift.closed_at)],
    [t("till.slip.float"), money(shift.opening_float_minor)],
    [t("till.slip.expected"), shift.expected_minor === null ? "—" : money(shift.expected_minor)],
    [t("till.slip.counted"), shift.counted_minor === null ? "—" : money(shift.counted_minor)],
    [t("till.slip.variance"), shift.variance_minor === null ? "—" : money(shift.variance_minor)],
  ];
  return (
    <section className="till-slip" aria-label={t("till.slip.title")}>
      <h2>{t("till.slip.title")}</h2>
      <dl>
        {rows.map(([label, value]) => (
          <div key={label} className="till-slip__row">
            <dt>{label}</dt>
            <dd dir="auto">{value}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}
