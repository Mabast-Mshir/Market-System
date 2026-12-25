import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, Navigate, useParams } from "react-router-dom";
import { ApiError, apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { Dialog } from "../../components/Dialog";
import { StackTable } from "../../components/StackTable";
import { apiErrorText } from "../../lib/errors";
import { isUnknownOutcome } from "../../lib/outcome";
import { retryAll } from "../../lib/pendingLines";
import { timeoutSignal } from "../../lib/timeoutSignal";
import { useMounted } from "../../lib/useMounted";
import { useScansRefused } from "../../lib/useScansRefused";
import { usePending } from "../../lib/usePending";
import { businessDayAt } from "../reports/storeTime";
import { DifferenceWords, isDifferent } from "./differenceWords";
import { LineChanges, sameLines } from "./LineChanges";
import { asDamaged, productOf, valuesOf } from "./lines";
import { PendingNotice } from "./PendingNotice";
import { OneTab } from "./OneTab";
import { ALWAYS, read, receiptKey, useChecksOfLines, useOrder, useReceipt, WRITE_MS } from "./receiptData";
import type { Difference, Posted, ReceiptLine } from "./types";
import { useWords } from "./words";

export function DifferencesPage() {
  const { t } = useTranslation();
  const id = useParams().id!;
  return (
    <>
      <p><Link to={`/goods-in/${id}`} className="row-link">{t("goodsIn.diff.back")}</Link></p>
      <OneTab id={id}><Differences key={id} id={id} /></OneTab>
    </>
  );
}

/** The last look before the goods go into stock: what came beside what was ordered. */
function Differences({ id }: { id: string }) {
  const { t } = useTranslation();
  const store = useAuth().me!.store;
  const words = useWords();
  const queryClient = useQueryClient();
  const mounted = useMounted();
  const pending = usePending(id);
  const { queue } = pending;
  const query = useReceipt(id);
  const receipt = query.data;
  useChecksOfLines(id, query, pending);
  const order = useOrder(receipt?.order_id);
  const differences = useQuery({
    queryKey: ["goods-in", "differences", id],
    queryFn: () => read<{ items: Difference[] }>(`/api/goods-in/${id}/differences`),
    staleTime: 0,
    ...ALWAYS,
  });
  const items = differences.data?.items;
  const [asking, setAsking] = useState(false);
  const scanned = useScansRefused();
  /** The lines the clerk is looking at: what finishing is about. */
  const [seen, setSeen] = useState<readonly ReceiptLine[] | null>(null);
  /** What a colleague did to them since; the page shows the lines as they are now. */
  const [changes, setChanges] = useState<{ before: readonly ReceiptLine[]; now: readonly ReceiptLine[] } | null>(null);
  const notice = useRef<HTMLDivElement>(null);
  /** Lines the server refused for their dates. */
  const [refused, setRefused] = useState<string[]>([]);
  const problems = useRef<HTMLDivElement>(null);

  const finish = useMutation({
    ...ALWAYS,
    mutationFn: (looked: readonly ReceiptLine[]) =>
      apiFetch<Posted>(`/api/goods-in/${id}/post`, { method: "POST", json: { lines: looked.map((l) => ({ id: l.id, version: l.version })) }, signal: timeoutSignal(WRITE_MS) }),
    onMutate: () => queue.setFinishing(true),
    onSuccess: ({ receipt: now }) => {
      queue.setFinishing(false);
      queue.dropChecks();
      queue.retry(); // a line that came too late is refused, and then shown as not in this delivery
      for (const key of [["orders"], ["stock"], ["suggestions"], ["goods-in", "list"], ["products"]]) void queryClient.invalidateQueries({ queryKey: key });
      if (!mounted.current) return void queryClient.invalidateQueries({ queryKey: receiptKey(id) });
      queryClient.setQueryData(receiptKey(id), now); // this page then gives way to the finished delivery
    },
    // Nothing here waits for another answer: the clerk could not go on until it came.
    onError: (e, looked) => {
      // The clerk may have gone back to receiving: then that page says it.
      queue.setFinishing(false, mounted.current ? null : isUnknownOutcome(e) ? t("goodsIn.finishUnsure") : apiErrorText(e));
      if (!mounted.current) return void queryClient.invalidateQueries({ queryKey: receiptKey(id) });
      if (e instanceof ApiError && e.code === "receipt_lines_changed") {
        setRefused([]);
        void Promise.all([query.refetch(), differences.refetch()]).then(([lines]) => {
          if (lines.isSuccess && mounted.current) show(looked, lines.data.lines);
        });
        return;
      }
      const lines = e instanceof ApiError && (e.code === "expiry_required" || e.code === "already_expired")
        ? (e.details as { line_ids: string[] }).line_ids
        : [];
      setRefused(lines);
      void query.refetch();
    },
  });
  /** Looks once more, as a colleague may have added a line, and only then asks. */
  const look = useMutation({
    ...ALWAYS,
    mutationFn: async () => {
      const shown = JSON.stringify(items);
      const [lines, now] = await Promise.all([query.refetch({ throwOnError: true }), differences.refetch({ throwOnError: true }), order.refetch()]);
      return { same: JSON.stringify(now.data?.items) === shown, status: lines.data!.status, now: lines.data!.lines };
    },
    onMutate: () => {
      finish.reset();
      queue.setFinishing(false);
    },
    onSuccess: ({ same, status, now }) => {
      if (!mounted.current || status !== "draft") return;
      if (!same || !sameLines(seen!, now)) return show(seen!, now);
      setChanges(null);
      setAsking(true);
    },
  });
  function show(before: readonly ReceiptLine[], now: readonly ReceiptLine[]) {
    setChanges({ before, now });
    setSeen(now);
  }
  useEffect(() => {
    if (changes) notice.current?.focus();
  }, [changes]);
  // What this clerk had pending belongs to what they look at; a colleague's lines are pointed out.
  const calm = pending.lines.length === 0;
  const fresh = receipt !== undefined && query.isFetchedAfterMount && calm;
  const own = useRef(true);
  useEffect(() => {
    if (!calm) own.current = true;
    if (!fresh || !own.current) return;
    own.current = false;
    setSeen(receipt.lines);
  }, [calm, fresh, receipt]);

  const lines = receipt?.lines ?? [];
  const busy = new Set(pending.lines.map((l) => l.id));
  const today = businessDayAt(new Date(), store.timezone, store.business_day_cutoff ?? "04:00");
  const entering = lines.filter((l) => l.quantity > 0 && !busy.has(l.id));
  const undated = entering.filter((l) => l.expiry_date === null && (l.track_expiry || refused.includes(l.id)));
  const passed = entering.filter((l) => l.expiry_date !== null && (l.expiry_date < today || refused.includes(l.id)));
  const faulty = undated.length + passed.length;
  useEffect(() => {
    if (refused.length > 0) problems.current?.focus();
  }, [refused]);

  const error = (!receipt && query.error) || (!items && differences.error);
  if (error) {
    return (
      <section>
        <PendingNotice pending={pending} />
        <p role="alert" className="form-error">{apiErrorText(error)}</p>
        <p><button type="button" className="btn" onClick={() => { void query.refetch(); void differences.refetch(); }}>{t("orders.tryAgain")}</button></p>
      </section>
    );
  }
  if (!receipt || !items) return <p role="status" className="center-note">{t("app.loading")}</p>;
  if (receipt.status !== "draft") return <Navigate to={`/goods-in/${id}`} replace />;

  const ordered = receipt.order_id !== null;
  const different = items.filter((d) => ordered && isDifferent(d));
  const same = items.filter((d) => !different.includes(d));
  const before = ordered && items.some((d) => d.received_before > 0);
  const table = (rows: Difference[]) => (
    <StackTable
      columns={[
        { label: t("goodsIn.product") },
        ...(ordered ? [{ label: t("goodsIn.diff.ordered"), num: true }] : []),
        ...(before ? [{ label: t("goodsIn.diff.before"), num: true }] : []),
        { label: t("goodsIn.diff.now"), num: true },
        { label: t("goodsIn.diff.result") },
      ]}
      rows={rows.map((d) => ({
        key: d.product_id,
        cells: [
          <><strong dir="auto">{words.name(d)}</strong> <span dir="ltr">{d.sku}</span></>,
          ...(ordered ? [words.amount(d.ordered, d.unit_type)] : []),
          ...(before ? [d.received_before === 0 ? "—" : words.amount(d.received_before, d.unit_type)] : []),
          words.amount(d.received_now, d.unit_type),
          ordered || d.damaged > 0 ? <DifferenceWords of={d} /> : "—",
        ],
      }))}
    />
  );
  const lineList = (rows: ReceiptLine[], action: (l: ReceiptLine) => React.ReactNode) => (
    <ul className="left-over">
      {rows.map((l) => (
        <li key={l.id}>
          <span><strong dir="auto">{words.name(l)}</strong> · {words.amount(l.quantity, l.unit_type)}{l.expiry_date && <> · {words.day(l.expiry_date)}</>}</span>{" "}
          {action(l)}
        </li>
      ))}
    </ul>
  );
  const enterDate = (l: ReceiptLine) => <Link className="btn" to={`/goods-in/${id}`} state={{ line: l.id }}>{t("goodsIn.diff.enterDate")}</Link>;

  const number = receipt.order_number;
  const closed = order.data && order.data.status !== "sent" && order.data.status !== "partly_received";
  const effect = !ordered ? null
    : closed ? t("goodsIn.diff.orderClosed", { number })
    : t(items.some((d) => d.short > 0) ? "goodsIn.diff.orderStays" : "goodsIn.diff.orderDone", { number });
  const unchecked = new Set(pending.checks.filter((c) => !c.differs).map((c) => c.lineId)).size;
  const ready = pending.lines.length === 0 && pending.checks.length === 0 && faulty === 0 && lines.length > 0 && seen !== null;

  return (
    <section aria-labelledby="diff-title">
      <h1 id="diff-title">{t("goodsIn.diff.title")}</h1>
      <p>
        <bdi>{receipt.supplier_name}</bdi> · {number ? <bdi dir="ltr" className="whole">{number}</bdi> : t("goodsIn.noOrder")}
      </p>
      <PendingNotice pending={pending}><p>{t("goodsIn.diff.pendingText")}</p></PendingNotice>
      <div role="status">{scanned && <p className="banner banner--warning">{t("goodsIn.diff.scanned")}</p>}</div>
      {changes && (
        <div ref={notice} role="alert" tabIndex={-1} className="banner banner--warning">
          <p><strong>{t("goodsIn.diff.changed")}</strong></p>
          <LineChanges before={changes.before} now={changes.now} />
        </div>
      )}
      <div ref={problems} tabIndex={-1}>
        {undated.length > 0 && (
          <div className="banner banner--warning">
            <p><strong>{t("goodsIn.diff.datesNeeded")}</strong></p>
            {lineList(undated, enterDate)}
          </div>
        )}
        {passed.length > 0 && (
          <div className="banner banner--warning">
            <p><strong>{t("goodsIn.diff.datesPassed")}</strong></p>
            {lineList(passed, (l) => (
              <span className="row-actions">
                <button
                  type="button"
                  className="btn btn--primary"
                  aria-label={t("goodsIn.form.asDamagedNamed", { name: words.name(l) })}
                  onClick={() => {
                    setRefused((now) => now.filter((r) => r !== l.id));
                    queue.put(productOf(l), asDamaged(valuesOf(l)), l);
                  }}
                >
                  {t("goodsIn.form.asDamaged")}
                </button>
                {enterDate(l)}
              </span>
            ))}
          </div>
        )}
      </div>

      {lines.length === 0 && <p>{t("goodsIn.diff.empty")}</p>}
      {different.length > 0 && <><h2 className="h-small">{t("goodsIn.diff.different")}</h2>{table(different)}</>}
      {ordered && different.length === 0 && items.length > 0 && <p>✓ {t("goodsIn.diff.none")}</p>}
      {same.length > 0 && <><h2 className="h-small">{t(ordered ? "goodsIn.diff.same" : "goodsIn.diff.goods")}</h2>{table(same)}</>}

      {pending.lines.length > 0 && <p className="form-note">{t("goodsIn.checkWait")}</p>}
      {unchecked > 0 && (
        <p className="form-note">
          {t("goodsIn.diff.unchecked", { count: unchecked })}{" "}
          <button type="button" className="btn" onClick={retryAll}>{t("pending.retry")}</button>
        </p>
      )}
      {look.error && <p role="alert" className="form-error">{apiErrorText(look.error)}</p>}
      {finish.error && refused.length === 0 && !(changes && finish.error instanceof ApiError && finish.error.code === "receipt_lines_changed") && (
        <p role="alert" className="form-error">{isUnknownOutcome(finish.error) ? t("goodsIn.diff.maybe") : apiErrorText(finish.error)}</p>
      )}
      <div className="toolbar">
        <button type="button" className="btn btn--primary" disabled={!ready || look.isPending || finish.isPending} onClick={() => look.mutate()}>
          {t(finish.isPending ? "goodsIn.diff.finishing" : "goodsIn.diff.finish")}
        </button>
      </div>
      {asking && (
        <Dialog title={t("goodsIn.diff.finish")} onClose={() => setAsking(false)}>
          <p>{t("goodsIn.diff.confirm")}</p>
          {effect && <p><strong>{effect}</strong></p>}
          <div className="toolbar">
            <button
              type="button"
              className="btn btn--primary"
              disabled={!ready}
              onClick={() => {
                setAsking(false);
                finish.mutate(seen!);
              }}
            >
              {t("goodsIn.diff.finish")}
            </button>
            <button type="button" className="btn" data-autofocus onClick={() => setAsking(false)}>{t("app.back")}</button>
          </div>
        </Dialog>
      )}
    </section>
  );
}
