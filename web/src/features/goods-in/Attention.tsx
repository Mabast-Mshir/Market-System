import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Changed, type Difference } from "../../components/Changed";
import { Dialog } from "../../components/Dialog";
import { apiErrorText } from "../../lib/errors";
import type { LineQueue, LineValues } from "../../lib/pendingLines";
import type { Row } from "./lines";
import { useWords } from "./words";

/** Why a line was not taken, and what the clerk can do about it. */
export function Attention({ row, queue, onEdit }: { row: Row; queue: LineQueue; onEdit: () => void }) {
  const { t } = useTranslation();
  const words = useWords();
  const [comparing, setComparing] = useState(false);
  const pending = row.pending!;
  const problem = pending.problem!;
  const name = words.name(row.product);
  const button = (label: string, act: () => void, primary = false) => (
    <button type="button" className={primary ? "btn btn--primary" : "btn"} onClick={act}>{label}</button>
  );
  const retry = button(t("orders.tryAgain"), () => queue.keepMine(row.id), true);
  // What was never stored is given up here; what may be stored is removed there too.
  const giveUp = pending.version > 0
    ? button(t("goodsIn.attention.dropChange"), () => queue.discard(row.id))
    : button(t("goodsIn.remove"), () => (pending.maybeStored ? queue.remove(row.product, row, row.values) : queue.discard(row.id)));

  let text: string;
  let choices: React.ReactNode;
  if (problem.stored) {
    text = t("goodsIn.attention.changed");
    choices = button(t("goodsIn.attention.compare"), () => setComparing(true), true);
  } else if (problem.code === "line_deleted" || problem.code === "idempotency_conflict") {
    text = t("goodsIn.attention.deleted");
    choices = <>{button(t("goodsIn.attention.addAgain"), () => queue.addAgain(row.id), true)}{button(t("goodsIn.attention.leaveOut"), () => queue.discard(row.id))}</>;
  } else if (problem.code === "receipt_posted" || problem.code === "receipt_cancelled") {
    text = t(problem.code === "receipt_posted" ? "goodsIn.attention.finished" : "goodsIn.attention.cancelled");
    choices = button(t("goodsIn.attention.dismiss"), () => queue.discard(row.id));
  } else if (problem.code === "server_failed") {
    text = t("goodsIn.attention.serverFailed");
    choices = <>{retry}{giveUp}</>;
  } else {
    text = apiErrorText(problem.error);
    choices = <>{pending.deleted ? retry : button(t("goodsIn.change"), onEdit, true)}{giveUp}</>;
  }

  const both = (field: string, read: (v: LineValues, pack: number | null) => string): Difference => ({
    key: field, field: t(`goodsIn.${field}`),
    stored: read(problem.stored!, problem.stored!.pack_size), mine: read(row.values, problem.stored!.pack_size),
  });
  const unit = row.product.unit_type;
  const differences = problem.stored
    ? [
        both("quantity", (v, pack) => words.packed(v.quantity, pack, unit)),
        both("damaged", (v) => words.amount(v.damaged_quantity, unit)),
        both("expiry", (v) => (v.expiry_date ? words.day(v.expiry_date) : "—")),
        both("lot", (v) => v.lot_code ?? "—"),
        ...(row.values.pack_cost_minor !== undefined
          ? [both("cost", (v) => (v.pack_cost_minor == null ? t("goodsIn.costMissing") : t("goodsIn.costPer", { cost: words.money(v.pack_cost_minor), size: words.amount(v.pack_size!, unit) })))]
          : []),
      ].filter((d) => d.stored !== d.mine)
    : [];
  const decide = (act: () => void) => () => {
    setComparing(false);
    act();
  };
  return (
    <>
      <span className="line-note line-note--warn">{text}</span>
      <div className="row-actions">{choices}</div>
      {comparing && problem.stored && (
        <Dialog title={t("goodsIn.attention.changed")} onClose={() => setComparing(false)}>
          <Changed
            note={t(pending.deleted ? "goodsIn.attention.removedText" : "goodsIn.attention.changedText", { name })}
            differences={pending.deleted ? [] : differences}
            busy={false}
            useStoredLabel={t("goodsIn.attention.theirs")}
            saveMineLabel={t(pending.deleted ? "goodsIn.attention.removeAnyway" : "goodsIn.attention.mine")}
            onUseStored={decide(() => queue.useTheirs(row.id))}
            onSaveMine={decide(() => queue.keepMine(row.id))}
            onClose={() => setComparing(false)}
          />
        </Dialog>
      )}
    </>
  );
}
