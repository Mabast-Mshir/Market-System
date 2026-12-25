import { useTranslation } from "react-i18next";
import type { Difference } from "./types";
import { useWords } from "./words";

export const isDifferent = (d: Difference) => d.not_ordered || d.short > 0 || d.over > 0 || d.damaged > 0;

/** What became of one product of the order, in words. */
export function DifferenceWords({ of: d }: { of: Difference }) {
  const { t } = useTranslation();
  const { amount } = useWords();
  if (!isDifferent(d)) return <>✓ {t("goodsIn.diff.ok")}</>;
  const quantity = (n: number) => ({ quantity: amount(n, d.unit_type) });
  return (
    <ul className="plain-list">
      {d.not_ordered && <li><strong>{t("goodsIn.diff.notOrdered")}</strong></li>}
      {d.short > 0 && <li><strong>{t("goodsIn.diff.short", quantity(d.short))}</strong></li>}
      {d.over > 0 && !d.not_ordered && <li><strong>{t("goodsIn.diff.over", quantity(d.over))}</strong></li>}
      {d.damaged > 0 && <li>{t("goodsIn.diff.damaged", quantity(d.damaged))}</li>}
    </ul>
  );
}
