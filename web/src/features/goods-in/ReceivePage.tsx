import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { useLeaveGuard } from "../../components/LeaveGuard";
import { StackTable } from "../../components/StackTable";
import { StockScanBox, type Scanned } from "../../components/StockScanBox";
import { apiErrorText } from "../../lib/errors";
import type { LineProduct, LineValues } from "../../lib/pendingLines";
import { forgetUnsavedWork, unsavedWork, useUnsavedWork } from "../../lib/unsavedWork";
import { useMounted } from "../../lib/useMounted";
import { usePending } from "../../lib/usePending";
import type { OrderLine } from "../purchasing/types";
import { businessDayAt } from "../reports/storeTime";
import { baseUnitsText } from "../stock/quantity";
import { Attention } from "./Attention";
import { DeliveryNote } from "./DeliveryNote";
import { bigChange, formOf, newForm, rowsOf, toCome, type LineForm, type Row } from "./lines";
import { PendingNotice } from "./PendingNotice";
import { PostedDelivery } from "./PostedDelivery";
import { LineStateBadge, ReceiptBadge } from "./ReceiptBadge";
import { ALWAYS, receiptKey, useOrder, useReceipt } from "./receiptData";
import { CostChange, ReceiveLineForm } from "./ReceiveLineForm";
import type { Receipt } from "./types";
import { useWords } from "./words";

/** So many products of the order are listed at first: what was received should stay in reach. */
const FIRST = 6;

/** A product that was scanned and is on the delivery already. */
type Again = { found: Scanned; product: LineProduct };

function Draft({ receipt, stale }: { receipt: Receipt; stale: boolean }) {
  const { t } = useTranslation();
  const { me, can } = useAuth();
  const store = me!.store;
  const costs = can("costs.view");
  const words = useWords();
  const queryClient = useQueryClient();
  const mounted = useMounted();
  const location = useLocation();
  const navigate = useNavigate();
  const pending = usePending(receipt.id);
  const { queue } = pending;
  const order = useOrder(receipt.order_id).data;
  const rows = rowsOf(receipt.lines, pending.lines);
  const waiting = order ? toCome(order, rows) : new Map<string, number>();
  const orderLine = (productId: string): OrderLine | null => order?.lines.find((l) => l.product_id === productId) ?? null;

  const page = `goods-in:${receipt.id}`;
  const [restored, setRestored] = useState(() => unsavedWork(me!.id, store.id, page) as LineForm | null);
  const [form, setForm] = useState<LineForm | null>(restored);
  const [opened, setOpened] = useState<LineForm | null>(null);
  const [again, setAgain] = useState<Again | null>(null);
  const [said, setSaid] = useState("");
  const [all, setAll] = useState(false);
  const [removing, setRemoving] = useState<Row | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const scanner = useRef<HTMLInputElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (restored) forgetUnsavedWork();
  }, []);

  const typed = form !== null && JSON.stringify(form) !== JSON.stringify(opened);
  const leaving = useLeaveGuard(typed);
  useUnsavedWork(typed ? { userId: me!.id, storeId: store.id, page, value: form } : null);

  function open(next: LineForm) {
    setAgain(null);
    setSaid("");
    setRestored(null);
    setForm(next);
    setOpened(next);
  }
  const openRow = (row: Row) => open(formOf(row, store.currency_exponent));
  /** The box is ready for the next scan. */
  function ready() {
    setForm(null);
    setAgain(null);
    setRestored(null);
    scanner.current?.focus();
  }
  // Another page can send the clerk here to mend one line.
  const wanted = (location.state as { line?: string } | null)?.line;
  useEffect(() => {
    const row = wanted === undefined ? undefined : rows.find((r) => r.id === wanted);
    if (wanted !== undefined) void navigate(location.pathname, { replace: true, state: null });
    if (row && !row.pending?.problem) openRow(row);
  }, [wanted]);
  // The form or question stands above the lists: bring it into view on a phone.
  const shown = form ? form.product.id + (form.line?.id ?? "") : again?.product.id;
  useEffect(() => {
    if (shown !== undefined) panel.current?.scrollIntoView?.({ block: "nearest" });
  }, [shown]);

  /** A case that was scanned is one pack of its size; a scale label says its weight. */
  function formFor(found: Scanned, product: LineProduct): LineForm {
    const quantity = found.quantity;
    if (product.unit_type === "weight") return newForm(product, found.sku, quantity ? { count: baseUnitsText(quantity, "weight") } : {});
    return found.source === "case" && quantity
      ? newForm(product, found.sku, { unit: "packs", count: "1", pack: String(quantity) })
      : newForm(product, found.sku);
  }
  function scanned(found: Scanned) {
    if (typed) return setSaid(t("goodsIn.openFirst", { name: words.name(form.product) }));
    const product: LineProduct = { id: found.product_id, name: found.name, unit_type: found.unit_type, track_expiry: found.track_expiry };
    if (!rows.some((r) => r.product.id === product.id && !r.pending?.deleted)) return open(formFor(found, product));
    setForm(null);
    setSaid("");
    setAgain({ found, product });
  }
  function save(values: LineValues) {
    queue.put(form!.product, values, form!.line ?? undefined);
    setSaid("");
    ready();
  }
  /** One more of what was scanned: a case, a weighed piece, else the pack the line is counted in. */
  function step({ found }: Again, row: Row): number | null {
    if (found.source === "case" || found.source === "scale") return found.quantity;
    const pack = orderLine(row.product.id)?.pack_size ?? row.stored?.pack_size ?? 1;
    if (pack > 1) return pack;
    return row.product.unit_type === "weight" ? null : 1;
  }

  const cancel = useMutation({
    ...ALWAYS,
    mutationFn: () => apiFetch<Receipt>(`/api/goods-in/${receipt.id}/cancel`, { method: "POST" }),
    onSuccess: (now) => {
      queue.close();
      if (!mounted.current) return;
      queryClient.setQueryData(receiptKey(receipt.id), now);
      void queryClient.invalidateQueries({ queryKey: ["goods-in", "list"] });
    },
    onError: () => void queryClient.invalidateQueries({ queryKey: receiptKey(receipt.id) }),
  });

  const open_ = order?.lines.filter((ln) => (waiting.get(ln.product_id) ?? 0) > 0) ?? [];
  const today = businessDayAt(new Date(), store.timezone, store.business_day_cutoff ?? "04:00");
  const quantity = (row: Row) => words.packed(row.values.quantity, row.stored?.pack_size ?? orderLine(row.product.id)?.pack_size ?? null, row.product.unit_type);
  const nameOf = (id: string) => words.name(rows.find((r) => r.id === id)?.product ?? { name: {} });

  function costCell(row: Row) {
    const line = row.stored;
    if (row.values.pack_cost_minor !== undefined || !line) {
      const minor = row.values.pack_cost_minor;
      return minor == null ? "—" : words.money(minor);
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
        <StockScanBox onScan={scanned} inputRef={scanner} />
        <p role="status" className="receive__said">{said}</p>
        <div ref={panel}>
          {restored && form && <p role="status" className="banner banner--warning">{t("goodsIn.restored")}</p>}
          {form && (
            <ReceiveLineForm
              key={shown}
              form={form}
              onForm={setForm}
              stored={rows.find((r) => r.id === form.line?.id)?.stored ?? null}
              supplierId={receipt.supplier_id}
              orderLine={orderLine(form.product.id)}
              ordered={order !== undefined}
              missing={(waiting.get(form.product.id) ?? 0) + (rows.find((r) => r.id === form.line?.id)?.values.quantity ?? 0)}
              onSave={save}
              onClose={ready}
            />
          )}
          {again && (
            <div className="line-form">
              <h2>{t("goodsIn.again.title", { name: words.name(again.product) })}</h2>
              {rows.filter((r) => r.product.id === again.product.id && !r.pending?.deleted).map((row) => {
                const more = step(again, row);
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
                            {t(more > 1 && unit === "each" ? "goodsIn.again.addPack" : "goodsIn.again.add", { size: words.amount(more, unit) })}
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

      {order && !form && !again && (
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
                        scanned({ product_id, sku, name, unit_type, track_expiry: rows.find((r) => r.product.id === product_id)?.product.track_expiry ?? null, quantity: null, source: "name" });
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
            rows={[...rows].reverse().map((row) => {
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
                  v.damaged_quantity > 0 ? words.amount(v.damaged_quantity, product.unit_type) : "—",
                  <>
                    {v.expiry_date ? <bdi>{words.day(v.expiry_date)}</bdi> : product.track_expiry && v.quantity > 0 ? <span className="badge badge--warn">{t("goodsIn.noDate")}</span> : "—"}
                    {v.expiry_date && v.quantity > 0 && v.expiry_date < today && <> <span className="badge badge--warn">{t("goodsIn.pastDate")}</span></>}
                    {v.lot_code && <small className="line-note"><bdi>{v.lot_code}</bdi></small>}
                  </>,
                  ...(costs ? [costCell(row)] : []),
                  <>
                    <LineStateBadge state={row.pending?.state ?? "saved"} />
                    {gone && !problem && <small className="line-note">{t("goodsIn.removing")}</small>}
                    {problem && <Attention row={row} queue={queue} onEdit={() => openRow(row)} />}
                  </>,
                  !problem && !gone && (
                    <div className="row-actions">
                      <button type="button" className="btn" aria-label={t("goodsIn.changeNamed", { name })} disabled={typed} onClick={() => openRow(row)}>{t("goodsIn.change")}</button>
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
      <p><button type="button" className="btn" disabled={cancel.isPending} onClick={() => setCancelling(true)}>{t("goodsIn.cancel")}</button></p>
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
        ? <><Draft receipt={receipt} stale={query.isRefetchError} /><dl className="facts">{people}</dl></>
        : <><LeftOver receipt={receipt} id={id} /><PostedDelivery receipt={receipt} /></>}
    </section>
  );
}
