import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { useLeaveGuard } from "../../components/LeaveGuard";
import { StackTable } from "../../components/StackTable";
import { StockScanBox, type Scanned, type Taken } from "../../components/StockScanBox";
import { apiErrorText } from "../../lib/errors";
import type { LineProduct, LineValues } from "../../lib/pendingLines";
import { forgetUnsavedWork, isKept, unsavedWork, useUnsavedWork } from "../../lib/unsavedWork";
import { useMounted } from "../../lib/useMounted";
import { usePending } from "../../lib/usePending";
import type { OrderLine } from "../purchasing/types";
import type { Supply } from "../suppliers/types";
import { businessDayAt } from "../reports/storeTime";
import { Attention } from "./Attention";
import { DeliveryNote } from "./DeliveryNote";
import { addScan, bigChange, doubtOf, formOf, newForm, readForm, rowsOf, toCome, type Known, type LineForm, type Row } from "./lines";
import { OneTab } from "./OneTab";
import { PendingNotice } from "./PendingNotice";
import { PostedDelivery } from "./PostedDelivery";
import { LineStateBadge, ReceiptBadge } from "./ReceiptBadge";
import { ALWAYS, receiptKey, supplyKey, useOrder, useReceipt } from "./receiptData";
import { CostChange, ReceiveLineForm } from "./ReceiveLineForm";
import type { Receipt } from "./types";
import { useWords } from "./words";

/** So many products of the order are listed at first: what was received should stay in reach. */
const FIRST = 6;

/** A product that is on the delivery already, and its scans since. */
type Again = { product: LineProduct; found: readonly Scanned[] };
/** What survives a reload, in sessionStorage: no cost, and nothing about the supplier. */
type KeptWork = { form: LineForm | null; costTyped: boolean; waiting: readonly Scanned[] };

function Draft({ receipt, stale }: { receipt: Receipt; stale: boolean }) {
  const { t } = useTranslation();
  const { me, can } = useAuth();
  const store = me!.store;
  const exponent = store.currency_exponent;
  const costs = can("costs.view");
  const words = useWords();
  const queryClient = useQueryClient();
  const mounted = useMounted();
  const location = useLocation();
  const navigate = useNavigate();
  const pending = usePending(receipt.id);
  const { queue, finishing } = pending;
  const order = useOrder(receipt.order_id).data;
  const rows = rowsOf(receipt.lines, pending.lines);
  const waiting = order ? toCome(order, rows) : new Map<string, number>();
  const orderLine = (productId: string): OrderLine | null => order?.lines.find((l) => l.product_id === productId) ?? null;

  const page = `goods-in:${receipt.id}`;
  const [kept] = useState(() => (unsavedWork(me!.id, store.id, page) ?? queue.draft()) as KeptWork | null);
  const [restored, setRestored] = useState(kept?.form != null);
  const [form, setForm] = useState<LineForm | null>(kept?.form ?? null);
  /** The form as it was opened or as scans made it: anything else was typed. */
  const [opened, setOpened] = useState<LineForm | null>(null);
  const [again, setAgain] = useState<Again | null>(null);
  const [scans, setScans] = useState<readonly Scanned[]>(kept?.waiting ?? []);
  const [said, setSaid] = useState("");
  const [all, setAll] = useState(false);
  const [removing, setRemoving] = useState<Row | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const scanner = useRef<HTMLInputElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (kept) forgetUnsavedWork();
  }, []);

  const typed = form !== null && JSON.stringify(form) !== JSON.stringify(opened);
  const scannedOnly = again !== null && again.found.some((f) => f.source !== "name");
  const unsaved = typed || (form !== null && form.scans > 0) || scannedOnly || scans.length > 0;
  const leaving = useLeaveGuard(unsaved);
  const work: KeptWork | null = (form !== null && (typed || form.scans > 0)) || scans.length > 0
    ? { form: form && { ...form, cost: null }, costTyped: form?.cost != null, waiting: scans }
    : null;
  useUnsavedWork(work ? { userId: me!.id, storeId: store.id, page, value: { ...work, form } } : null);
  const stored = JSON.stringify(work);
  useEffect(() => queue.keepDraft(JSON.parse(stored)), [queue, stored]);
  useEffect(
    () => () => {
      if (!isKept(page)) queue.keepDraft(null); // left on purpose; a reload does not come by here
    },
    [queue, page],
  );
  // The clerk's own save, confirmed meanwhile, is what the open form now goes on from.
  const version = form?.line ? queue.versionNow(form.line) : null;
  useEffect(() => {
    if (version === null) return;
    const follow = (f: LineForm | null) => (f?.line && f.line.version < version ? { ...f, line: { ...f.line, version } } : f);
    setForm(follow);
    setOpened(follow);
  }, [version]);

  function open(next: LineForm, say = "") {
    setAgain(null);
    setSaid(say);
    setRestored(false);
    setForm(next);
    setOpened(next);
  }
  const openRow = (row: Row) => open(formOf(row, exponent));
  /** The box is ready for the next scan. */
  function ready() {
    setForm(null);
    setAgain(null);
    setRestored(false);
    scanner.current?.focus();
  }
  // Another page can send the clerk here to mend one line.
  const wanted = (location.state as { line?: string } | null)?.line;
  useEffect(() => {
    const row = wanted === undefined ? undefined : rows.find((r) => r.id === wanted);
    if (wanted !== undefined) void navigate(location.pathname, { replace: true, state: null });
    if (row && !row.pending?.problem && form === null) openRow(row);
  }, [wanted]);
  // The form or question stands above the lists: bring it into view on a phone.
  const shown = form ? form.product.id + (form.line?.id ?? "") : again?.product.id;
  useEffect(() => {
    if (shown !== undefined) panel.current?.scrollIntoView?.({ block: "nearest" });
  }, [shown]);

  /** As the open form knows it. */
  function knownOf(product: LineProduct): Known {
    const offers = queryClient.getQueryData<Supply>(supplyKey(product.id))?.suppliers;
    const line = rows.find((r) => r.id === form?.line?.id)?.stored;
    return {
      pack: orderLine(product.id)?.pack_size ?? offers?.find((o) => o.supplier_id === receipt.supplier_id)?.pack_size ?? (line && line.pack_size > 1 ? line.pack_size : null),
      track: product.track_expiry,
      cost: null,
    };
  }
  const amountOf = (f: LineForm) => {
    const { quantity: n } = readForm(f, knownOf(f.product), exponent);
    return n === null ? f.count : words.amount(n, f.product.unit_type);
  };
  function formFor(found: readonly Scanned[], product: LineProduct): LineForm {
    return found.filter((f) => f.source !== "name").reduce((f, scan) => addScan(f, scan, knownOf(product), exponent) ?? f, newForm(product));
  }

  /** One scan, in its turn. The same product goes on where it is open; another one waits until the
   *  open one is saved, which is done here only if nobody typed anything and nothing is missing. */
  function take(found: Scanned): Taken {
    const product: LineProduct = { id: found.product_id, name: found.name, unit_type: found.unit_type, track_expiry: found.track_expiry };
    const name = words.name(product);
    const wait = (other: LineProduct) => ({ wait: t("scanBox.waitingFor", { name, other: words.name(other) }) });
    if (finishing) return { refused: t("goodsIn.finishingRefused", { name }) };
    let say = "";
    if (form?.product.id === product.id) {
      if (found.source === "name") return true; // it is open
      const next = addScan(form, found, knownOf(product), exponent);
      if (!next) return product.unit_type === "weight" && found.quantity === null ? { wait: t("scanBox.waitingWeight", { name }) } : wait(product);
      if (!typed) setOpened(next);
      setForm(next);
      setSaid(next.count === "" ? "" : t("goodsIn.again.added", { name, quantity: amountOf(next) }));
      return true;
    }
    if (form) {
      const { values, date } = readForm(form, knownOf(form.product), exponent);
      const today = businessDayAt(new Date(), store.timezone, store.business_day_cutoff ?? "04:00");
      const untouched = !typed && form.scans === 0 && form.line !== null;
      const complete = !typed && form.counted && form.product.track_expiry !== null && values !== null && doubtOf(date, today) === null;
      if (!untouched && !complete) return wait(form.product);
      if (complete) {
        queue.put(form.product, values, form.line ?? undefined);
        say = t("goodsIn.added", { name: words.name(form.product), quantity: words.amount(values.quantity, form.product.unit_type) });
      }
    }
    if (again && again.product.id !== product.id) return wait(again.product);
    if (again) {
      setAgain({ ...again, found: [...again.found, found] });
      return true;
    }
    if (!rows.some((r) => r.product.id === product.id && !r.pending?.deleted)) {
      open(formFor([found], product), say);
      return true;
    }
    setForm(null);
    setSaid(say);
    setAgain({ product, found: [found] });
    return true;
  }
  function save(values: LineValues) {
    queue.put(form!.product, values, form!.line ?? undefined);
    setSaid("");
    ready();
  }
  /** What one scan adds to a line: a case, a weighed piece, else the pack the line is counted in. */
  function step(found: Scanned, row: Row): number | null {
    if (found.source === "case" || found.source === "scale") return found.quantity;
    const pack = orderLine(row.product.id)?.pack_size ?? row.stored?.pack_size ?? 1;
    if (pack > 1) return pack;
    return row.product.unit_type === "weight" ? null : 1;
  }

  const cancel = useMutation({
    ...ALWAYS,
    mutationFn: () => apiFetch<Receipt>(`/api/goods-in/${receipt.id}/cancel`, { method: "POST" }),
    onSuccess: (now) => {
      if (!mounted.current) return;
      queryClient.setQueryData(receiptKey(receipt.id), now);
      void queryClient.invalidateQueries({ queryKey: ["goods-in", "list"] });
    },
    onError: () => void queryClient.invalidateQueries({ queryKey: receiptKey(receipt.id) }),
  });

  const open_ = order?.lines.filter((ln) => (waiting.get(ln.product_id) ?? 0) > 0) ?? [];
  const today = businessDayAt(new Date(), store.timezone, store.business_day_cutoff ?? "04:00");
  const faulty = ({ product, values: v }: Row) => v.quantity > 0 && (v.expiry_date === null ? product.track_expiry === true : v.expiry_date < today);
  const urgent = (row: Row) => (row.pending?.problem ? 0 : faulty(row) ? 1 : row.pending?.state === "unsaved" ? 2 : 3);
  const inOrder = [...rows].reverse().sort((a, b) => urgent(a) - urgent(b)); // what needs the clerk, then the newest
  const quantity = (row: Row) => words.packed(row.values.quantity, row.stored?.pack_size ?? orderLine(row.product.id)?.pack_size ?? null, row.product.unit_type);
  const nameOf = (id: string) => words.name(rows.find((r) => r.id === id)?.product ?? { name: {} });

  function costCell(row: Row) {
    const line = row.stored;
    if (row.values.pack_cost_minor !== undefined || !line) {
      const minor = row.values.pack_cost_minor;
      return minor == null ? null : words.money(minor);
    }
    if (line.pack_cost_minor === null) return <span className="badge badge--warn">{t("goodsIn.costMissing")}</span>;
    const listed = orderLine(line.product_id);
    const before = listed && listed.pack_cost_minor !== null ? { pack: listed.pack_size, minor: listed.pack_cost_minor } : null;
    const change = before && line.cost_source === "typed" ? bigChange({ pack: line.pack_size, minor: line.pack_cost_minor }, before) : null;
    return (
      <>
        {t("goodsIn.costPer", { cost: words.money(line.pack_cost_minor), size: words.amount(line.pack_size, line.unit_type) })}
        {line.cost_source && <small className="line-note">{t(`goodsIn.costSource.${line.cost_source}`)}</small>}
        {change !== null && <CostChange change={change} before={before!} typedPack={line.pack_size} unit={line.unit_type} />}
      </>
    );
  }

  return (
    <>
      {stale && <p role="status" className="form-note">{t("goodsIn.stale")}</p>}
      {finishing && <p role="status" className="banner banner--warning"><strong>{t("goodsIn.finishing")}</strong></p>}
      {pending.finishProblem && <p role="alert" className="banner banner--warning">{pending.finishProblem}</p>}
      <PendingNotice pending={pending} />
      {pending.costLost.map((id) => (
        <div key={id} role="status" className="banner banner--warning banner__line">
          {t("goodsIn.costLost", { name: nameOf(id) })}
          <button
            type="button"
            className="btn"
            onClick={() => {
              const row = rows.find((r) => r.id === id);
              queue.costSeen(id);
              if (row) openRow(row);
            }}
          >
            {t("goodsIn.costLostOpen")}
          </button>
        </div>
      ))}

      <div className="receive">
        <StockScanBox
          take={take}
          inputRef={scanner}
          initial={kept?.waiting}
          onWaiting={setScans}
          snapshot={() => () => setForm(form)}
          stillTyping={(field) => !panel.current?.contains(field)}
        />
        <p role="status" className="receive__said">{said}</p>
        <div ref={panel}>
          {restored && form && (
            <p role="status" className="banner banner--warning">
              {t("goodsIn.restored")} {kept?.costTyped && !form.cost && t("goodsIn.restoredCost")}
            </p>
          )}
          {form && !finishing && (
            <ReceiveLineForm
              key={shown}
              form={form}
              onForm={(change) => setForm((now) => now && change(now))}
              stored={rows.find((r) => r.id === form.line?.id)?.stored ?? null}
              supplierId={receipt.supplier_id}
              orderLine={orderLine(form.product.id)}
              ordered={order !== undefined}
              missing={(waiting.get(form.product.id) ?? 0) + (rows.find((r) => r.id === form.line?.id)?.values.quantity ?? 0)}
              onSave={save}
              onClose={ready}
            />
          )}
          {again && !finishing && (
            <div className="line-form">
              <h2>{t("goodsIn.again.title", { name: words.name(again.product) })}</h2>
              {rows.filter((r) => r.product.id === again.product.id && !r.pending?.deleted).map((row) => {
                const steps = again.found.map((f) => step(f, row));
                const more = steps.includes(null) ? null : (steps as number[]).reduce((x, y) => x + y, 0);
                const packs = steps.every((n) => n === steps[0]) && (steps[0] ?? 0) > 1;
                const unit = row.product.unit_type;
                return (
                  <div key={row.id} className="next-step">
                    <p>
                      <strong>{quantity(row)}</strong>
                      {row.values.expiry_date && <> · {t("goodsIn.expiry")} {words.day(row.values.expiry_date)}</>}
                    </p>
                    {row.pending?.problem ? (
                      <p className="form-note">{t("goodsIn.again.attention")}</p>
                    ) : (
                      <div className="row-actions">
                        {more !== null && (
                          <button
                            type="button"
                            className="btn btn--primary"
                            onClick={() => {
                              const values = { ...row.values, quantity: row.values.quantity + more };
                              queue.put(row.product, values, row);
                              setSaid(t("goodsIn.again.added", { name: words.name(row.product), quantity: words.amount(values.quantity, unit) }));
                              ready();
                            }}
                          >
                            {t(packs && unit === "each" ? "goodsIn.again.addPacks" : "goodsIn.again.add", { count: steps.length, size: words.amount(more, unit) })}
                          </button>
                        )}
                        <button type="button" className="btn" onClick={() => openRow(row)}>{t("goodsIn.change")}</button>
                      </div>
                    )}
                  </div>
                );
              })}
              <div className="row-actions">
                <button type="button" className="btn" onClick={() => open(formFor(again.found, again.product))}>
                  {t(again.product.track_expiry === false ? "goodsIn.again.otherLine" : "goodsIn.again.other")}
                </button>
                <button type="button" className="btn" onClick={ready}>{t("app.close")}</button>
              </div>
            </div>
          )}
        </div>
      </div>

      {order && !form && !again && !finishing && (
        <section aria-labelledby="to-come" className="receive__part">
          <h2 id="to-come">{t("goodsIn.toCome")}</h2>
          {open_.length === 0 ? (
            <p>✓ {t("goodsIn.allCame")}</p>
          ) : (
            <>
              <p className="form-note">{t("goodsIn.toComeHint")}</p>
              <ul className="found">
                {(all ? open_ : open_.slice(0, FIRST)).map((ln) => (
                  <li key={ln.id}>
                    <button
                      type="button"
                      className="btn"
                      onClick={() => {
                        const { sku, name, unit_type, product_id } = ln;
                        take({ product_id, sku, name, unit_type, track_expiry: rows.find((r) => r.product.id === product_id)?.product.track_expiry ?? null, quantity: null, source: "name" });
                      }}
                    >
                      <strong dir="auto">{words.name(ln)}</strong>
                      <small>{words.packed(waiting.get(ln.product_id)!, ln.pack_size, ln.unit_type)}</small>
                    </button>
                  </li>
                ))}
              </ul>
              {!all && open_.length > FIRST && (
                <p><button type="button" className="btn" onClick={() => setAll(true)}>{t("goodsIn.showAll", { count: open_.length })}</button></p>
              )}
            </>
          )}
        </section>
      )}

      <section aria-labelledby="received" className="receive__part">
        <h2 id="received">{t("goodsIn.received")}</h2>
        {rows.length === 0 && <p>{t("goodsIn.nothing")}</p>}
        {rows.length > 0 && (
          <StackTable
            columns={[
              { label: t("goodsIn.product") },
              { label: t("goodsIn.quantity"), num: true },
              { label: t("goodsIn.damaged"), num: true },
              { label: t("goodsIn.expiry") },
              ...(costs ? [{ label: t("goodsIn.cost"), num: true }] : []),
              { label: t("goodsIn.state") },
              { label: t("app.actions"), hidden: true },
            ]}
            rows={inOrder.map((row) => {
              const { values: v, product } = row;
              const problem = row.pending?.problem;
              const gone = row.pending?.deleted ?? false;
              const name = words.name(product);
              return {
                key: row.id,
                className: problem ? "row--attention" : undefined,
                cells: [
                  <>
                    <strong dir="auto">{name}</strong>
                    {order && !orderLine(product.id) && <> <span className="badge badge--plain">{t("goodsIn.notOrdered")}</span></>}
                  </>,
                  quantity(row),
                  v.damaged_quantity > 0 ? words.amount(v.damaged_quantity, product.unit_type) : null,
                  v.expiry_date === null
                    ? faulty(row) ? <span className="badge badge--warn">{t("goodsIn.noDate")}</span> : null
                    : (
                      <>
                        <bdi>{words.day(v.expiry_date)}</bdi>
                        {faulty(row) && <> <span className="badge badge--warn">{t("goodsIn.pastDate")}</span></>}
                        {v.lot_code && <small className="line-note"><bdi>{v.lot_code}</bdi></small>}
                      </>
                    ),
                  ...(costs ? [costCell(row)] : []),
                  <>
                    <LineStateBadge state={row.pending?.state ?? "saved"} />
                    {gone && !problem && <small className="line-note">{t("goodsIn.removing")}</small>}
                    {problem && <Attention row={row} queue={queue} onEdit={() => openRow(row)} />}
                  </>,
                  !problem && !gone && !finishing && (
                    <div className="row-actions">
                      <button type="button" className="btn" aria-label={t("goodsIn.changeNamed", { name })} disabled={unsaved} onClick={() => openRow(row)}>{t("goodsIn.change")}</button>
                      <button type="button" className="btn" aria-label={t("goodsIn.removeNamed", { name })} onClick={() => setRemoving(row)}>{t("goodsIn.remove")}</button>
                    </div>
                  ),
                ],
              };
            })}
          />
        )}
      </section>

      <div className="toolbar">
        <Link className="btn btn--primary" to={`/goods-in/${receipt.id}/differences`}>{t("goodsIn.check")}</Link>
      </div>
      <DeliveryNote receipt={receipt} />
      <p><button type="button" className="btn" disabled={cancel.isPending || finishing} onClick={() => setCancelling(true)}>{t("goodsIn.cancel")}</button></p>
      {cancel.isError && <p role="alert" className="form-error">{apiErrorText(cancel.error)}</p>}

      {removing && (
        <ConfirmDialog
          title={t("goodsIn.removeNamed", { name: words.name(removing.product) })}
          message={t("goodsIn.removeText", { name: words.name(removing.product), quantity: quantity(removing) })}
          confirm={t("goodsIn.remove")}
          onConfirm={() => {
            queue.remove(removing.product, removing, removing.values);
            if (form?.line?.id === removing.id) setForm(null);
            ready();
          }}
          onClose={() => setRemoving(null)}
        />
      )}
      {cancelling && (
        <ConfirmDialog
          title={t("goodsIn.cancel")}
          message={[t("goodsIn.cancelText"), ...(pending.lines.length > 0 ? [t("goodsIn.cancelPending")] : [])].join(" ")}
          confirm={t("goodsIn.cancel")}
          onConfirm={() => cancel.mutate()}
          onClose={() => setCancelling(false)}
        />
      )}
      {leaving.question}
    </>
  );
}

/** Lines that were still pending when the delivery was finished or cancelled: they did not get in. */
function LeftOver({ receipt, id }: { receipt: Receipt | undefined; id: string }) {
  const { t } = useTranslation();
  const words = useWords();
  const pending = usePending(id);
  if (pending.lines.length === 0) return null;
  const title = receipt ? "goodsIn.attention.leftTitle" : "goodsIn.received";
  return (
    <section aria-label={t(title)} className="banner banner--warning">
      <h2>{t(title)}</h2>
      {receipt && <p>{t("goodsIn.attention.leftText")}</p>}
      <ul className="left-over">
        {pending.lines.map((l) => (
          <li key={l.id}>
            <span>
              <strong dir="auto">{words.name(l.product)}</strong> · {words.amount(l.values.quantity, l.product.unit_type)}
              {l.values.damaged_quantity > 0 && <> · {t("goodsIn.diff.damaged", { quantity: words.amount(l.values.damaged_quantity, l.product.unit_type) })}</>}
              {l.values.expiry_date && <> · {t("goodsIn.expiry")} {words.day(l.values.expiry_date)}</>}
            </span>{" "}
            <LineStateBadge state={l.state} />{" "}
            {receipt && l.problem && <button type="button" className="btn" onClick={() => pending.queue.discard(l.id)}>{t("goodsIn.attention.dismiss")}</button>}
          </li>
        ))}
      </ul>
    </section>
  );
}

export function ReceivePage() {
  const { t } = useTranslation();
  const id = useParams().id!;
  const words = useWords();
  const query = useReceipt(id);
  const receipt = query.data;
  const title = useRef<HTMLHeadingElement>(null);
  const status = receipt?.status;
  const before = useRef(status);
  // Finished or cancelled here or by a colleague: the buttons are gone, the heading says so.
  useEffect(() => {
    if (before.current === "draft" && status !== "draft") title.current?.focus();
    before.current = status;
  }, [status]);

  if (!receipt) {
    return (
      <section>
        <p><Link to="/goods-in" className="row-link">{t("goodsIn.back")}</Link></p>
        {query.isError ? <p role="alert" className="form-error">{apiErrorText(query.error)}</p> : <p role="status" className="center-note">{t("app.loading")}</p>}
        {query.isError && <p><button type="button" className="btn" onClick={() => void query.refetch()}>{t("orders.tryAgain")}</button></p>}
        <LeftOver receipt={undefined} id={id} />
      </section>
    );
  }
  const draft = receipt.status === "draft";
  const orderText = receipt.order_id
    ? <>{t("goodsIn.order")} <Link to={`/orders/${receipt.order_id}`} className="row-link" dir="ltr">{receipt.order_number}</Link></>
    : t("goodsIn.noOrder");
  const people = (
    <>
      <div><dt>{t("goodsIn.started")}</dt><dd>{words.by(receipt.created_by_name, receipt.created_at)}</dd></div>
      <div>
        <dt>{t(draft ? "goodsIn.lastEdited" : receipt.status === "posted" ? "goodsIn.finishedAt" : "goodsIn.cancelledAt")}</dt>
        <dd>{words.by(receipt.updated_by_name, receipt.posted_at ?? receipt.cancelled_at ?? receipt.updated_at)}</dd>
      </div>
    </>
  );
  const facts = (
    <>
      <p className="receive__order">{orderText}</p>
      <dl className="facts">
        {receipt.number && <div><dt>{t("goodsIn.supplier")}</dt><dd><bdi>{receipt.supplier_name}</bdi></dd></div>}
        {people}
        {receipt.supplier_document && <div><dt>{t("goodsIn.note")}</dt><dd dir="auto">{receipt.supplier_document}</dd></div>}
      </dl>
    </>
  );
  return (
    <section key={id}>
      <p><Link to="/goods-in" className="row-link">{t("goodsIn.back")}</Link></p>
      <h1 ref={title} tabIndex={-1}>
        {receipt.number ? <>{t("goodsIn.posted.title")} <bdi dir="ltr">{receipt.number}</bdi></> : t("goodsIn.draftTitle", { supplier: receipt.supplier_name })}{" "}
        <ReceiptBadge status={receipt.status} />
      </h1>
      {draft ? <p className="receive__order">{orderText}</p> : facts}
      {draft
        ? <><OneTab id={id}><Draft receipt={receipt} stale={query.isRefetchError} /></OneTab><dl className="facts">{people}</dl></>
        : <><LeftOver receipt={receipt} id={id} /><PostedDelivery receipt={receipt} /></>}
    </section>
  );
}
