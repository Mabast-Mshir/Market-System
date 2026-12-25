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
import { useMounted } from "../../lib/useMounted";
import { usePending } from "../../lib/usePending";
import { businessDayAt } from "../reports/storeTime";
import { DifferenceWords, isDifferent } from "./differenceWords";
import { asDamaged, productOf, valuesOf } from "./lines";
import { PendingNotice } from "./PendingNotice";
import { ALWAYS, receiptKey, useOrder, useReceipt } from "./receiptData";
import type { Difference, Posted, ReceiptLine } from "./types";
import { useWords } from "./words";

/** The last look before the goods go into stock: what came beside what was ordered. */
export function DifferencesPage() {
  const { t } = useTranslation();
  const id = useParams().id!;
  const store = useAuth().me!.store;
  const words = useWords();
  const queryClient = useQueryClient();
  const mounted = useMounted();
  const pending = usePending(id);
  const query = useReceipt(id);
  const receipt = query.data;
  const order = useOrder(receipt?.order_id);
  const differences = useQuery({
    queryKey: ["goods-in", "differences", id],
    queryFn: () => apiFetch<{ items: Difference[] }>(`/api/goods-in/${id}/differences`),
    staleTime: 0,
    ...ALWAYS,
  });
  const items = differences.data?.items;
  const [asking, setAsking] = useState(false);
  const [changed, setChanged] = useState(false);
  /** Lines the server refused for their dates. */
  const [refused, setRefused] = useState<string[]>([]);
  const problems = useRef<HTMLDivElement>(null);

  const finish = useMutation({
    ...ALWAYS,
    mutationFn: () => apiFetch<Posted>(`/api/goods-in/${id}/post`, { method: "POST" }),
    onSuccess: ({ receipt: now }) => {
      pending.queue.close();
      for (const key of [["orders"], ["stock"], ["suggestions"], ["goods-in", "list"], ["products"]]) void queryClient.invalidateQueries({ queryKey: key });
      if (!mounted.current) return void queryClient.invalidateQueries({ queryKey: receiptKey(id) });
      queryClient.setQueryData(receiptKey(id), now); // this page then gives way to the finished delivery
    },
    onError: (e) => {
      if (!mounted.current) return;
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
      const seen = JSON.stringify(items);
      const [lines, now] = await Promise.all([query.refetch({ throwOnError: true }), differences.refetch({ throwOnError: true }), order.refetch()]);
      return { same: JSON.stringify(now.data?.items) === seen, status: lines.data?.status };
    },
    onMutate: () => finish.reset(),
    onSuccess: ({ same, status }) => {
      if (!mounted.current || status !== "draft") return;
      setChanged(!same);
      setAsking(same);
    },
  });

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

  const back = <p><Link to={`/goods-in/${id}`} className="row-link">{t("goodsIn.diff.back")}</Link></p>;
  const error = (!receipt && query.error) || (!items && differences.error);
  if (error) {
    return (
      <section>
        {back}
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
  const ready = pending.lines.length === 0 && faulty === 0 && lines.length > 0;

  return (
    <section aria-labelledby="diff-title">
      {back}
      <h1 id="diff-title">{t("goodsIn.diff.title")}</h1>
      <p>
        <bdi>{receipt.supplier_name}</bdi> · {number ? <bdi dir="ltr" className="whole">{number}</bdi> : t("goodsIn.noOrder")}
      </p>
      <PendingNotice pending={pending}><p>{t("goodsIn.diff.pendingText")}</p></PendingNotice>
      {changed && <p role="alert" className="banner banner--warning">{t("goodsIn.diff.changed")}</p>}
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
                    pending.queue.put(productOf(l), asDamaged(valuesOf(l)), l);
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
      {(finish.error ?? look.error) && refused.length === 0 && (
        <p role="alert" className="form-error">
          {finish.error && isUnknownOutcome(finish.error) ? t("goodsIn.diff.maybe") : apiErrorText(finish.error ?? look.error)}
        </p>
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
                setChanged(false);
                finish.mutate();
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
