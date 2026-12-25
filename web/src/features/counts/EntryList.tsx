import { useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { useAuth } from "../../app/auth";
import { StackTable } from "../../components/StackTable";
import { apiErrorText } from "../../lib/errors";
import type { Area, LineProduct, PendingEntry } from "../../lib/pendingLines";
import { usePendingEntries } from "../../lib/usePending";
import { LineStateBadge } from "../goods-in/ReceiptBadge";
import { useWords } from "../goods-in/words";
import { refreshEntries, useEntries } from "./countData";
import type { Entry } from "./types";

type Row = { id: string; product: LineProduct; area: Area; quantity: number; by: string; at: string | null; pending: PendingEntry | null; notFound: boolean };

/** Why an entry was not taken, and what the clerk can do about it. */
export function EntryProblem({ countId, entry, onEdit }: { countId: string; entry: PendingEntry; onEdit?: () => void }) {
  const { t } = useTranslation();
  const client = useQueryClient();
  const { queue } = usePendingEntries(countId);
  const words = useWords();
  const { code, error } = entry.problem!;
  const leave = <button type="button" className="btn" onClick={() => queue.discard(entry.id)}>{t("goodsIn.attention.leaveOut")}</button>;
  const again = <button type="button" className="btn btn--primary" onClick={() => queue.keepMine(entry.id)}>{t("orders.tryAgain")}</button>;
  let text = apiErrorText(error);
  let choices = <>{again}{leave}</>;
  if (code === "in_other_count") text = t("counts.attention.other", { number: words.document((error.details as { number: string }).number) });
  else if (code === "product_not_in_count") choices = leave;
  else if (code === "entries_changed") {
    text = t("counts.attention.changed");
    choices = <>{onEdit && <button type="button" className="btn btn--primary" onClick={() => { void refreshEntries(client, countId); onEdit(); }}>{t("counts.attention.look")}</button>}{leave}</>;
  } else if (code === "entry_too_old") {
    choices = <>{onEdit && <button type="button" className="btn btn--primary" onClick={onEdit}>{t("counts.again")}</button>}{leave}</>;
  } else if (code === "entry_replaced") {
    const { reason, at, number } = error.details as { reason: string; at: string; number: string | null };
    text = t(`counts.notUsed.${reason}`, { time: words.apart(words.lately(at)), number: words.document(number ?? ""), quantity: words.amount(entry.values.quantity, entry.product.unit_type) });
    choices = <>{onEdit && <button type="button" className="btn btn--primary" onClick={onEdit}>{t("counts.again")}</button>}<button type="button" className="btn" onClick={() => queue.discard(entry.id)}>{t("goodsIn.attention.dismiss")}</button></>;
  } else if (code === "idempotency_conflict") choices = <><button type="button" className="btn btn--primary" onClick={() => queue.addAgain(entry.id)}>{t("orders.tryAgain")}</button>{leave}</>;
  else if (code === "count_posted" || code === "count_cancelled") {
    text = t(code === "count_posted" ? "counts.attention.posted" : "counts.attention.cancelled");
    choices = <button type="button" className="btn" onClick={() => queue.discard(entry.id)}>{t("goodsIn.attention.dismiss")}</button>;
  } else if (code === "server_failed") text = t("goodsIn.attention.serverFailed");
  return (
    <>
      <span className="line-note line-note--warn">{text}</span>
      <div className="row-actions">{choices}</div>
    </>
  );
}

/** Everything counted so far, by everyone, the latest first; without `onAgain` only to read. */
export function EntryList({ countId, live, busy = false, onAgain, onTakeOut }: {
  countId: string;
  /** Others may be adding to it. */
  live: boolean;
  busy?: boolean;
  onAgain?: (product: LineProduct, area: Area, pending: PendingEntry | null) => void;
  onTakeOut?: (product: LineProduct) => void;
}) {
  const { t } = useTranslation();
  const words = useWords();
  const me = useAuth().me!;
  const { lines, checks, queue } = usePendingEntries(countId);
  const query = useEntries(countId, live);
  const stored = query.data?.pages.flatMap((p) => p.items) ?? [];
  // What a waiting entry takes the place of is gone for this user already.
  const replaced = new Set(lines.filter((l) => !l.problem).flatMap((l) => l.values.replaces ?? []));
  const waiting = new Set(lines.map((l) => l.id));
  const urgent = (r: Row) => (r.pending?.problem || checks.some((c) => c.lineId === r.id && c.differs) ? 0 : r.pending?.state === "unsaved" ? 1 : 2);
  const rows: Row[] = [
    ...(onAgain ? [...lines].reverse() : []).filter((l) => !replaced.has(l.id)).map((l): Row => ({
      id: l.id, product: l.product, area: l.values.area, quantity: l.values.quantity, by: me.display_name, at: null, pending: l, notFound: false,
    })),
    ...stored.filter((e) => !waiting.has(e.id) && !replaced.has(e.id)).map((e: Entry): Row => ({
      id: e.id, product: { id: e.product_id, name: e.name, unit_type: e.unit_type, track_expiry: null }, area: e.area,
      quantity: e.quantity, by: e.counted_by_name ?? "—", at: e.counted_at, pending: null, notFound: e.not_found === true,
    })),
  ].sort((a, b) => urgent(a) - urgent(b));
  /** Codes of entries that are not on the page: they still hold up finishing. */
  const elsewhere = checks.filter((c) => !rows.some((r) => r.id === c.lineId));

  return (
    <section aria-labelledby="counted" className="receive__part">
      <h2 id="counted">{t("counts.counted")}</h2>
      {query.isError && <p role="alert" className="form-error">{apiErrorText(query.error)} <button type="button" className="btn" onClick={() => void query.refetch()}>{t("orders.tryAgain")}</button></p>}
      {elsewhere.map((c) => (
        <div key={c.code} className="banner banner--warning banner__line">
          <span>{c.differs ? words.codeNow(c, c.differs.now) : <><bdi dir="ltr">{c.code}</bdi>: {t("scanBox.notChecked")}</>}</span>
          <button type="button" className="btn" onClick={() => queue.dropChecks(c.lineId)}>{t("counts.right")}</button>
        </div>
      ))}
      {query.isPending && rows.length === 0 && <p role="status" className="center-note">{t("app.loading")}</p>}
      {query.isSuccess && rows.length === 0 && <p>{t(onAgain ? "counts.nothing" : "counts.nothingCounted")}</p>}
      {rows.length > 0 && (
        <StackTable
          columns={[
            { label: t("goodsIn.product") },
            { label: t("counts.countedColumn"), num: true },
            { label: t("counts.where") },
            { label: t("counts.by") },
            ...(onAgain ? [{ label: t("goodsIn.state") }, { label: t("app.actions"), hidden: true }] : []),
          ]}
          rows={rows.map((row) => {
            const { product, pending } = row;
            const name = words.name(product);
            const wrong = checks.filter((c) => c.lineId === row.id && c.differs);
            const place = t(`counts.areas.${row.area}`);
            return {
              key: row.id,
              className: pending?.problem || wrong.length > 0 ? "row--attention" : undefined,
              cells: [
                <strong dir="auto">{name}</strong>,
                <strong>{words.amount(row.quantity, product.unit_type)}</strong>,
                row.notFound ? t("counts.setToZero") : place,
                row.at ? words.by(row.by, row.at, true) : <bdi>{row.by}</bdi>,
                ...(onAgain ? [
                  <>
                    <LineStateBadge state={wrong.length > 0 ? "attention" : (pending?.state ?? "saved")} />
                    {wrong.length === 0 && checks.some((c) => c.lineId === row.id) && <small className="line-note line-note--warn">{t("scanBox.notChecked")}</small>}
                    {wrong.map((c) => <small key={c.code} className="line-note line-note--warn">{words.codeNow(c, c.differs!.now)}</small>)}
                    {wrong.length > 0 && <button type="button" className="btn" onClick={() => queue.dropChecks(row.id)}>{t("counts.right")}</button>}
                    {pending?.problem && <EntryProblem countId={countId} entry={pending} onEdit={() => onAgain(product, row.area, pending)} />}
                  </>,
                  !pending?.problem && (
                    <div className="row-actions">
                      <button type="button" className="btn" disabled={busy} aria-label={t("counts.changeNamed", { name, area: place })} onClick={() => onAgain(product, row.area, null)}>{t("goodsIn.change")}</button>
                      <button type="button" className="btn" aria-label={t("counts.takeOutNamed", { name })} onClick={() => onTakeOut?.(product)}>{t("counts.takeOut")}</button>
                    </div>
                  ),
                ] : []),
              ],
            };
          })}
        />
      )}
      {query.hasNextPage && (
        <p className="center-note">
          <button type="button" className="btn" disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>{t("app.loadMore")}</button>
        </p>
      )}
    </section>
  );
}
