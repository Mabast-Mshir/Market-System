import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { StackTable } from "../../components/StackTable";
import { alreadyRecorded } from "../../lib/alreadyRecorded";
import { useScansRefused } from "../../lib/useScansRefused";
import { CorrectLineDialog } from "./CorrectLineDialog";
import { DifferenceWords, isDifferent } from "./differenceWords";
import { ALWAYS } from "./receiptData";
import type { Difference, Receipt, ReceiptLine } from "./types";
import { useWords } from "./words";

type Values = Pick<ReceiptLine["effective"], "quantity" | "pack_size" | "pack_cost_minor" | "lot_code" | "expiry_date">;

/** A finished or cancelled delivery: what was posted, what is true now, and who corrected it why. */
export function PostedDelivery({ receipt }: { receipt: Receipt }) {
  const { t } = useTranslation();
  const { me, can } = useAuth();
  const costs = can("costs.view");
  const words = useWords();
  const posted = receipt.status === "posted";
  const correct = posted && can("goods_in.correct");
  const [open, setOpen] = useState<ReceiptLine | null>(null);
  const [said, setSaid] = useState<string | null>(null);
  const scanned = useScansRefused();
  const differences = useQuery({
    queryKey: ["goods-in", "differences", receipt.id],
    queryFn: () => apiFetch<{ items: Difference[] }>(`/api/goods-in/${receipt.id}/differences`),
    enabled: posted && receipt.order_id !== null,
    ...ALWAYS,
  });
  const different = differences.data?.items.filter(isDifferent) ?? [];

  const cost = (v: Values, unit: ReceiptLine["unit_type"]) =>
    v.pack_cost_minor === null ? t("goodsIn.costMissing") : t("goodsIn.costPer", { cost: words.money(v.pack_cost_minor), size: words.amount(v.pack_size, unit) });
  const date = (v: Values) => (v.expiry_date ? words.day(v.expiry_date) : "—");
  /** The value now, and the one it was posted with if that was another. */
  const now = (line: ReceiptLine, read: (v: Values) => string) => {
    const [is, was] = [read(line.effective), read(line)];
    return is === was ? is : <><strong>{is}</strong><small className="line-note">{t("goodsIn.posted.was", { value: was })}</small></>;
  };
  const corrected = receipt.lines.flatMap((line) =>
    line.corrections.map((made, i) => ({ line, made, before: (i === 0 ? line : line.corrections[i - 1]) as Values })));

  return (
    <>
      {said && <p role="status" className="banner">{said}</p>}
      <div role="status">{scanned && <p className="banner banner--warning">{t("goodsIn.posted.scanned")}</p>}</div>
      <StackTable
        columns={[
          { label: t("goodsIn.product") },
          { label: t("goodsIn.posted.received"), num: true },
          { label: t("goodsIn.damaged"), num: true },
          { label: t("goodsIn.expiry") },
          { label: t("goodsIn.lot") },
          ...(costs ? [{ label: t("goodsIn.cost"), num: true }] : []),
          ...(correct ? [{ label: t("app.actions"), hidden: true }] : []),
        ]}
        rows={receipt.lines.map((ln) => ({
          key: ln.id,
          cells: [
            <><strong dir="auto">{words.name(ln)}</strong> <span dir="ltr">{ln.sku}</span>{ln.not_ordered && <> <span className="badge badge--plain">{t("goodsIn.notOrdered")}</span></>}</>,
            now(ln, (v) => words.amount(v.quantity, ln.unit_type)),
            ln.damaged_quantity > 0 ? words.amount(ln.damaged_quantity, ln.unit_type) : "—",
            now(ln, date),
            now(ln, (v) => v.lot_code ?? "—"),
            ...(costs ? [now(ln, (v) => cost(v, ln.unit_type))] : []),
            ...(correct
              ? [<button type="button" className="btn" aria-label={t("goodsIn.posted.correctNamed", { name: words.name(ln) })} onClick={() => { setSaid(null); setOpen(ln); }}>{t("goodsIn.posted.correct")}</button>]
              : []),
          ],
        }))}
      />
      {corrected.length > 0 && (
        <section aria-labelledby="corrections">
          <h2 id="corrections">{t("goodsIn.posted.corrections")}</h2>
          <ul className="corrections">
            {corrected.map(({ line, made, before }) => {
              const changes: [string, string, string][] = [
                ["quantity", words.amount(before.quantity, line.unit_type), words.amount(made.quantity, line.unit_type)],
                ["expiry", date(before), date(made)],
                ["lot", before.lot_code ?? "—", made.lot_code ?? "—"],
                ...(costs ? [["cost", cost(before, line.unit_type), cost(made, line.unit_type)] as [string, string, string]] : []),
              ];
              return (
                <li key={made.id}>
                  <strong dir="auto">{words.name(line)}</strong>
                  {changes.filter(([, a, b]) => a !== b).map(([field, a, b]) => (
                    <span key={field}>{t("goodsIn.posted.change", { field: t(`goodsIn.${field}`), before: a, after: b })}</span>
                  ))}
                  <span>{t("goodsIn.posted.reason", { reason: made.reason })}</span>
                  <span className="line-note">{words.by(made.corrected_by_name, made.corrected_at)}</span>
                  {made.counted_since && <span className="line-note line-note--warn">{t("goodsIn.posted.counted", { number: made.counted_since.number })}</span>}
                  {made.average_replayed === false && <span className="line-note line-note--warn">{t("goodsIn.posted.notReplayed")}</span>}
                </li>
              );
            })}
          </ul>
        </section>
      )}
      {different.length > 0 && (
        <section aria-labelledby="posted-diff">
          <h2 id="posted-diff">{t("goodsIn.diff.different")}</h2>
          <StackTable
            columns={[{ label: t("goodsIn.product") }, { label: t("goodsIn.diff.ordered"), num: true }, { label: t("goodsIn.diff.result") }]}
            rows={different.map((d) => ({
              key: d.product_id,
              cells: [<strong dir="auto">{words.name(d)}</strong>, words.amount(d.ordered, d.unit_type), <DifferenceWords of={d} />],
            }))}
          />
        </section>
      )}
      {posted && (
        <p className="form-note">
          {t("goodsIn.posted.leftOut")} <Link to="/goods-in/new" className="row-link">{t("goodsIn.new")}</Link>
        </p>
      )}
      {open && (
        <CorrectLineDialog
          receipt={receipt}
          line={open}
          onDone={(replayedAt) => {
            setOpen(null);
            setSaid(replayedAt ? alreadyRecorded(replayedAt, me!.store.timezone) : t("goodsIn.correct.saved"));
          }}
          onClose={() => setOpen(null)}
        />
      )}
    </>
  );
}
