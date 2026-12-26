import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { useAuth } from "../../app/auth";
import { StackTable } from "../../components/StackTable";
import { errorMessage } from "../../i18n";
import { useWords } from "../goods-in/words";
import type { ReviewLine, ReviewTotals } from "./types";

/** An entry that waited shorter than this is not worth a word. */
const LATE_S = 120;

/** "3 pieces missing", "2 pieces extra", or that it agrees: never told by the colour alone. */
export function useDifferenceText(): (line: Pick<ReviewLine, "difference" | "unit_type">) => string {
  const { t } = useTranslation();
  const words = useWords();
  return ({ difference, unit_type }) =>
    difference === 0 ? t("counts.agrees") : t(difference < 0 ? "counts.missing" : "counts.extra", { quantity: words.amount(Math.abs(difference), unit_type) });
}

/** Why a product could not be corrected. What is not one of the server's own codes is a fault of the program. */
const failureText = (code: string | null, other: string): string => errorMessage({ code: code ?? "", message: other });

/** The counted products beside what was expected of them. */
export function ReviewTable({ lines, actions }: { lines: readonly ReviewLine[]; actions?: (line: ReviewLine) => ReactNode }) {
  const { t } = useTranslation();
  const { can } = useAuth();
  const words = useWords();
  const difference = useDifferenceText();
  const costs = can("costs.view");
  return (
    <StackTable
      columns={[
        { label: t("goodsIn.product") },
        { label: t("counts.countedColumn"), num: true },
        { label: t("counts.expected"), num: true },
        { label: t("counts.difference"), num: true },
        ...(costs ? [{ label: t("counts.value"), num: true }] : []),
        ...(actions ? [{ label: t("app.actions"), hidden: true }] : []),
      ]}
      rows={lines.map((line) => ({
        key: line.product_id,
        className: line.result === "failed" ? "row--attention" : undefined,
        cells: [
          <><strong dir="auto">{words.name(line)}</strong><small className="line-note"><bdi dir="ltr">{line.sku}</bdi></small></>,
          <>
            <span className="amount">{words.amount(line.counted, line.unit_type)}</span>
            {line.late_seconds >= LATE_S && <small className="line-note">{t("counts.sentLater", { time: words.lasted(line.late_seconds) })}</small>}
          </>,
          <>
            <span className="amount">{words.amount(line.expected, line.unit_type)}</span>
            {line.records_changed !== 0 && (
              <small className="line-note">{t(line.records_changed > 0 ? "counts.recordsUp" : "counts.recordsDown", { quantity: words.amount(Math.abs(line.records_changed), line.unit_type) })}</small>
            )}
          </>,
          <>
            <strong className={line.difference < 0 ? "amount qty--negative" : "amount"}>{difference(line)}</strong>
            {line.result === "failed" && <small className="line-note line-note--warn">⚠ {t("counts.failed", { reason: failureText(line.error, t("counts.failedOther")) })}</small>}
          </>,
          ...(costs ? [line.difference === 0 ? null : line.value_minor === null ? <span className="badge badge--warn">{t("goodsIn.costMissing")}</span> : <bdi>{words.money(line.value_minor)}</bdi>] : []),
          ...(actions ? [actions(line)] : []),
        ],
      }))}
    />
  );
}

/** How much was counted, how much differs, and what that is worth, for whoever may see it. */
export function Totals({ totals }: { totals: ReviewTotals }) {
  const { t } = useTranslation();
  const words = useWords();
  return (
    <dl className="facts count-totals">
      <div><dt>{t("counts.totals.products")}</dt><dd>{words.number(totals.products)}</dd></div>
      <div><dt>{t("counts.totals.different")}</dt><dd>{words.number(totals.different)}</dd></div>
      {totals.missing_minor !== null && <div><dt>{t("counts.totals.missing")}</dt><dd><bdi>{words.money(totals.missing_minor)}</bdi></dd></div>}
      {totals.surplus_minor !== null && <div><dt>{t("counts.totals.extra")}</dt><dd><bdi>{words.money(totals.surplus_minor)}</bdi></dd></div>}
      {(totals.without_cost ?? 0) > 0 && <div><dt>{t("counts.totals.withoutCost")}</dt><dd>{words.number(totals.without_cost!)}</dd></div>}
    </dl>
  );
}
