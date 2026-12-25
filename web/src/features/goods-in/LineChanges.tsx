import { useTranslation } from "react-i18next";
import type { ReceiptLine } from "./types";
import { useWords } from "./words";

const versions = (lines: readonly ReceiptLine[]) => JSON.stringify(lines.map((l) => [l.id, l.version]).sort());
export const sameLines = (a: readonly ReceiptLine[], b: readonly ReceiptLine[]): boolean => versions(a) === versions(b);

/** What became of the lines of a delivery between two looks at it. */
export function LineChanges({ before, now }: { before: readonly ReceiptLine[]; now: readonly ReceiptLine[] }) {
  const { t } = useTranslation();
  const words = useWords();
  const amount = (l: ReceiptLine) => words.amount(l.quantity, l.unit_type);
  const old = new Map(before.map((l) => [l.id, l]));
  const left = new Set(now.map((l) => l.id));
  const date = (l: ReceiptLine) => (l.expiry_date ? words.day(l.expiry_date) : "—");
  const said: string[] = [];
  for (const l of now) {
    const name = words.name(l);
    const was = old.get(l.id);
    if (!was) said.push(t("goodsIn.diff.lineAdded", { name, quantity: amount(l) }));
    else if (was.version !== l.version) {
      const changes: [string, string, string][] = [
        [name, amount(was), amount(l)],
        [`${name}, ${t("goodsIn.damaged")}`, words.amount(was.damaged_quantity, l.unit_type), words.amount(l.damaged_quantity, l.unit_type)],
        [`${name}, ${t("goodsIn.expiry")}`, date(was), date(l)],
        [`${name}, ${t("goodsIn.lot")}`, was.lot_code ?? "—", l.lot_code ?? "—"],
      ];
      const real = changes.filter(([, a, b]) => a !== b);
      said.push(...real.map(([what, a, b]) => t("goodsIn.diff.lineChanged", { name: what, before: a, after: b })));
      if (real.length === 0) said.push(t("goodsIn.diff.lineTouched", { name })); // its cost
    }
  }
  for (const l of before) if (!left.has(l.id)) said.push(t("goodsIn.diff.lineRemoved", { name: words.name(l), quantity: amount(l) }));
  return <ul>{said.map((text) => <li key={text}>{text}</li>)}</ul>;
}
