import { useMutation, useQueryClient } from "@tanstack/react-query";
import { memo, useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { ApiError, apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { Changed, type Difference } from "../../components/Changed";
import { Field } from "../../components/Field";
import { useLeaveGuard } from "../../components/LeaveGuard";
import { StackTable } from "../../components/StackTable";
import { apiErrorText } from "../../lib/errors";
import { useFocusInvalid } from "../../lib/focus";
import { amountExample, formatDay, formatMoney, formatQuantity } from "../../lib/format";
import { isUnknownOutcome } from "../../lib/outcome";
import { useFormKeys } from "../../lib/requestKeys";
import { useUnsavedWork } from "../../lib/unsavedWork";
import { useMounted } from "../../lib/useMounted";
import { displayName, type UnitType } from "../products/types";
import { displayQuantity } from "../stock/display";
import { useAllSuppliers } from "../suppliers/useAllSuppliers";
import { AddProduct } from "./AddProduct";
import { OrderActions } from "./OrderActions";
import {
  bodyOf, costText, draftOf, holds, isValid, lineTotal, orderTotal, readLine, rebase, shownAs,
  type LineDraft, type OrderBody, type OrderDraft,
} from "./orderForm";
import { orderKeys, sendKeyed } from "./orderKeys";
import { SendDialog } from "./SendDialog";
import type { Order, OrderMade } from "./types";
import { timeoutSignal } from "../../lib/timeoutSignal";
import { ALWAYS, read, WRITE_MS } from "../goods-in/receiptData";

type Column = "packs" | "pack" | "cost";
/** What is typed over which version (null: a new order). */
export type Typed = { base: Order | null; draft: OrderDraft };
/** The name of an order's page in unsavedWork.ts. */
export const pageOf = (orderId: string | undefined) => `order:${orderId ?? "new"}`;
type Saved = { saved: Order; replayedAt?: string | null } | { conflict: Order };

const Cell = memo(function Cell({ id, column, value, unit, label, error, onEdit }: {
  id: string;
  column: Column;
  value: string;
  unit: UnitType;
  label: string;
  error: string | null;
  onEdit: (id: string, column: Column, value: string) => void;
}) {
  const { t } = useTranslation();
  const whole = column === "packs" || (column === "pack" && unit === "each");
  const noteId = `${id}-${column}`;
  return (
    <>
      <input
        className={column === "cost" ? "cell-input cell-input--wide" : "cell-input"}
        aria-label={label}
        aria-invalid={error ? true : undefined}
        aria-describedby={error ? noteId : undefined}
        dir="ltr"
        inputMode={whole ? "numeric" : "decimal"}
        autoComplete="off"
        value={value}
        onFocus={(e) => e.target.select()}
        onChange={(e) => onEdit(id, column, e.target.value)}
      />
      {column === "pack" && <span aria-hidden="true"> {t(`orders.unit.${unit}`)}</span>}
      {error && <span id={noteId} className="field__error">{error}</span>}
    </>
  );
});

/**
 * A new order (`order` null) or a draft. `order` is the newest version read: the form takes it
 * over while nothing is typed. What is typed is given up only when the user says so.
 */
export function OrderEditor({ order, restored, onDirty, onStored, onProblem }: {
  order: Order | null;
  /** What was typed before the session expired: the form goes on from it. */
  restored?: Typed;
  onDirty: (dirty: boolean) => void;
  /** The stored order changed, and nothing typed is left over. */
  onStored: (order: Order) => void;
  /** Something was not done; `now` is the order as it is, if it was read again. */
  onProblem: (problem: unknown, now: Order | null) => void;
}) {
  const { t, i18n } = useTranslation();
  const { me, can } = useAuth();
  const store = me!.store;
  const { currency_code: currency, currency_exponent: exponent } = store;
  const lang = i18n.resolvedLanguage ?? "en";
  const costs = can("costs.view");
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const keys = useFormKeys(orderKeys);
  const suppliers = useAllSuppliers();

  /** The version the form started from. */
  const [base, setBase] = useState(restored ? restored.base : order);
  const [draft, setDraft] = useState<OrderDraft>(() => restored?.draft ?? draftOf(order));
  const latest = useRef(draft);
  latest.current = draft;
  const [conflict, setConflict] = useState<Order | null>(null);
  const [invalid, setInvalid] = useState<{ supplier: boolean } | null>(null);
  const [sending, setSending] = useState(false);
  const mounted = useMounted();
  const form = useRef<HTMLFormElement>(null);
  const linesTitle = useRef<HTMLHeadingElement>(null);

  const baseShown = useMemo(() => shownAs(draftOf(base), exponent), [base, exponent]);
  const dirty = shownAs(draft, exponent) !== baseShown;
  useEffect(() => onDirty(dirty), [dirty, onDirty]);
  const leaving = useLeaveGuard(dirty);
  useUnsavedWork(
    dirty ? { userId: me!.id, storeId: store.id, page: pageOf(base?.id), value: { base, draft } satisfies Typed } : null,
  );

  const values = draft.lines.map((ln) => readLine(ln, exponent));
  const name = (row: { name: Record<string, string> }) => displayName(row.name, store.default_locale);

  const save = useMutation({
    ...ALWAYS,
    mutationFn: async ({ body, over }: { body: OrderBody; over: Order | null; sent: string; then?: () => void }): Promise<Saved> => {
      if (over === null) {
        const { replayed_at, ...made } = await sendKeyed(keys, JSON.stringify([store.id, "create", body]), (idempotency_key) =>
          apiFetch<OrderMade>("/api/purchase-orders", { method: "POST", json: { ...body, idempotency_key }, signal: timeoutSignal(WRITE_MS) }));
        return { saved: made, replayedAt: replayed_at };
      }
      const path = `/api/purchase-orders/${over.id}`;
      try {
        return { saved: await apiFetch<Order>(path, { method: "PUT", json: { ...body, expected_updated_at: over.updated_at }, signal: timeoutSignal(WRITE_MS) }) };
      } catch (e) {
        if (!(e instanceof ApiError) || (e.code !== "order_changed" && e.code !== "order_not_draft")) throw e;
        const now = await read<Order>(path);
        return now.status === "draft" && holds(now, body) ? { saved: now } : { conflict: now };
      }
    },
    onSuccess: (result, { over, sent, then }) => {
      if ("conflict" in result) return setConflict(result.conflict);
      const { saved, replayedAt } = result;
      // The form is gone, perhaps with the user: whoever is here now reads the order afresh.
      if (!mounted.current) return void queryClient.invalidateQueries({ queryKey: ["orders"] });
      queryClient.setQueryData(["orders", "detail", saved.id], saved);
      void queryClient.invalidateQueries({ queryKey: ["orders", "list"] });
      void queryClient.invalidateQueries({ queryKey: ["suggestions"] });
      if (over === null) {
        if (leaving.release()) void navigate(`/orders/${saved.id}`, { replace: true, state: { made: "created", replayedAt: replayedAt ?? null } });
        return;
      }
      setBase(saved);
      setConflict(null);
      setInvalid(null);
      // What was typed while it was being saved is still to be saved.
      if (shownAs(latest.current, exponent) === sent) {
        setDraft(draftOf(saved));
        then?.();
      }
    },
    onError: () => setConflict(null),
  });
  useFocusInvalid(form, invalid);

  function startFrom(stored: Order) {
    setBase(stored);
    setDraft(draftOf(stored));
    setConflict(null);
    setInvalid(null);
  }
  // A colleague's version arrived and nothing is typed here: go on from that one.
  const newer = order !== null && base !== null && Date.parse(order.updated_at) > Date.parse(base.updated_at);
  if (newer && !dirty && !conflict && !save.isPending && order.status === "draft") startFrom(order);

  function edit(change: (d: OrderDraft) => OrderDraft) {
    if (!save.isPending) save.reset(); // a running save goes on, and Save waits for it
    setDraft(change);
  }
  const editRef = useRef(edit);
  editRef.current = edit;
  const editCell = useCallback(
    (id: string, column: Column, value: string) =>
      editRef.current((d) => ({ ...d, lines: d.lines.map((ln) => (ln.product_id === id ? { ...ln, [column]: value } : ln)) })),
    [],
  );
  function addLine(line: LineDraft): boolean {
    if (draft.lines.some((ln) => ln.product_id === line.product_id)) return false;
    edit((d) => (d.lines.some((ln) => ln.product_id === line.product_id) ? d : { ...d, lines: [...d.lines, line] }));
    return true;
  }

  /** What is on the form, if it can be sent; otherwise the faulty fields are marked. */
  function checked(): OrderBody | null {
    const faulty = { supplier: draft.supplier_id === "" };
    if (faulty.supplier || !values.every((v) => isValid(v, costs))) {
      setInvalid(faulty);
      return null;
    }
    setInvalid(null);
    return bodyOf(draft, costs, exponent);
  }
  function submit(then?: () => void) {
    if (save.isPending) return;
    const body = checked();
    if (body) save.mutate({ body, over: base, sent: shownAs(draft, exponent), then });
  }
  function send() {
    if (dirty) submit(() => setSending(true));
    else setSending(true);
  }
  function saveMine(stored: Order) {
    const mine = rebase(draft, stored, costs);
    setBase(stored);
    setDraft(mine);
    save.mutate({ body: bodyOf(mine, costs, exponent), over: stored, sent: shownAs(mine, exponent) });
  }

  /** The draft as it is now, taken over by the form; null if it is no draft any more. */
  async function reread(): Promise<Order | null> {
    const now = await read<Order>(`/api/purchase-orders/${base!.id}`);
    if (!mounted.current) return null;
    if (now.status !== "draft") {
      onProblem(null, now);
      return null;
    }
    startFrom(now);
    onStored(now);
    return now;
  }
  async function mark(version: Order): Promise<Order | null> {
    try {
      const sent = await apiFetch<Order>(`/api/purchase-orders/${version.id}/send`, {
        method: "POST",
        json: { expected_updated_at: version.updated_at },
        signal: timeoutSignal(WRITE_MS),
      });
      onStored(sent);
      return null;
    } catch (e) {
      if (!(e instanceof ApiError) || (e.code !== "order_changed" && e.code !== "order_not_draft")) throw e;
      return reread();
    }
  }

  // ---- a colleague's version beside this one ----
  const pack = (n: number, unit: UnitType) => displayQuantity(n, unit, lang);
  const money = (minor: number | null) => (minor === null ? t("orders.costMissing") : formatMoney(minor, exponent, currency, lang));
  function differences(now: Order): Difference[] {
    const day = (d: string | null) => (d ? formatDay(d, lang) : "—");
    const supplierName = (id: string) => (id === now.supplier_id ? now.supplier_name : suppliers.data?.find((s) => s.id === id)?.name ?? base?.supplier_name ?? "—");
    const say = (packs: number, size: number, unit: UnitType, cost: number | null) =>
      `${formatQuantity(packs, "each", lang)} × ${pack(size, unit)}${costs ? ` · ${money(cost)}` : ""}`;
    const rows: Difference[] = [
      { key: "supplier", field: t("orders.supplier"), stored: now.supplier_name, mine: supplierName(draft.supplier_id) },
      { key: "expected", field: t("orders.expected"), stored: day(now.expected_date), mine: day(draft.expected_date || null) },
      { key: "notes", field: t("orders.notes"), stored: now.notes ?? "—", mine: draft.notes.trim() || "—" },
    ];
    const mine = new Map(draft.lines.map((ln, i) => [ln.product_id, { ln, v: values[i] }]));
    for (const ln of now.lines) {
      const own = mine.get(ln.product_id);
      mine.delete(ln.product_id);
      rows.push({
        key: ln.product_id,
        field: name(ln),
        stored: say(ln.packs, ln.pack_size, ln.unit_type, ln.pack_cost_minor),
        mine: own ? say(own.v.packs!, own.v.packSize!, ln.unit_type, own.v.cost) : t("orders.notOn"),
      });
    }
    for (const { ln, v } of mine.values()) {
      rows.push({ key: ln.product_id, field: name(ln), stored: t("orders.notOn"), mine: say(v.packs!, v.packSize!, ln.unit_type, v.cost) });
    }
    return rows.filter((r) => r.stored !== r.mine);
  }
  if (conflict) {
    const open = conflict.status === "draft";
    const byProduct = new Map(conflict.lines.map((ln) => [ln.product_id, ln]));
    const resized = !costs && draft.lines.some((ln, i) => {
      const row = byProduct.get(ln.product_id);
      return row !== undefined && row.pack_size !== values[i].packSize;
    });
    return (
      <section className="card" aria-label={t("orders.changedTitle")}>
        {leaving.question}
        <Changed
          key={conflict.updated_at}
          note={open ? t("orders.changedNote") : t("orders.movedOnNote", { status: t(`orders.statuses.${conflict.status}`) })}
          differences={differences(conflict)}
          busy={save.isPending}
          useStoredLabel={t("orders.useStored")}
          saveMineLabel={t("orders.saveMine")}
          onUseStored={() => {
            if (open) startFrom(conflict);
            onStored(conflict);
          }}
          onSaveMine={open ? () => saveMine(conflict) : undefined}
          onClose={() => {
            setConflict(null);
            save.reset();
          }}
        >
          {open && resized && <p>{t("orders.packsFromStored")}</p>}
          <p className="form-note">{t("orders.useStoredHint")}</p>
        </Changed>
        {save.isError && <p role="alert" className="form-error">{apiErrorText(save.error)}</p>}
      </section>
    );
  }

  // ---- the form ----
  const supplier = suppliers.data?.find((s) => s.id === draft.supplier_id);
  const supplierName = supplier?.name ?? (base?.supplier_id === draft.supplier_id ? base.supplier_name : "");
  const choices = (suppliers.data ?? []).filter((s) => s.active || s.id === draft.supplier_id);
  const inactive = supplier ? !supplier.active : base !== null && base.supplier_id === draft.supplier_id && !base.supplier_active;
  const total = orderTotal(values);
  const sendable = base !== null && !inactive && draft.lines.length > 0;

  const failure = save.error;
  function failureText(e: unknown): string {
    if (!(e instanceof ApiError)) return apiErrorText(e);
    if (base === null && isUnknownOutcome(e)) return `${apiErrorText(e)} ${t("orders.maybe")}`;
    const details = (e.details ?? {}) as { product_id?: string; missing?: string[] };
    // Only a pack size that changed at the supplier meanwhile can need this permission here.
    if (e.code === "forbidden" && !costs && details.missing?.includes("costs.view")) return t("orders.packChanged");
    const line = draft.lines.find((ln) => ln.product_id === details.product_id);
    return line ? `${name(line)}: ${apiErrorText(e)}` : apiErrorText(e);
  }

  const columns = [
    { label: t("orders.product") },
    { label: t("orders.packs") },
    { label: t("orders.packSize") },
    ...(costs ? [{ label: `${t("orders.packCost")} (${currency})` }, { label: t("orders.lineTotal"), num: true }] : []),
    { label: t("app.actions"), hidden: true },
  ];
  const rows = draft.lines.map((ln, i) => {
    const v = values[i];
    const label = (key: string) => t("orders.of", { field: t(key), name: name(ln) });
    const cell = { id: ln.product_id, unit: ln.unit_type, onEdit: editCell };
    const each = (n: number) => (ln.unit_type === "weight" ? pack(n, "weight") : t("orders.pieces", { count: n, amount: pack(n, "each") }));
    return {
      key: ln.product_id,
      cells: [
        <>
          <strong dir="auto">{name(ln)}</strong> <span dir="ltr">{ln.sku}</span>{" "}
          {ln.discontinued && <span className="badge badge--warn">{t("orders.discontinued")}</span>}
          {ln.supplier_sku && <small className="line-note">{t("orders.supplierSku")}: <bdi dir="ltr">{ln.supplier_sku}</bdi></small>}
          {ln.known === null && <small className="line-note">{t("orders.notListed")}</small>}
        </>,
        <>
          <Cell {...cell} column="packs" value={ln.packs} label={label("orders.packs")} error={invalid && v.packs === null ? t("orders.packsInvalid") : null} />
          {v.packs !== null && v.packSize !== null && <span className="line-note">{t("orders.makes", { amount: each(v.packs * v.packSize) })}</span>}
        </>,
        // Without costs.view a pack the supplier lists stays as it is: it may have a cost.
        costs || ln.known === null
          ? <Cell {...cell} column="pack" value={ln.pack} label={label(`orders.packSizeIn.${ln.unit_type}`)} error={invalid && v.packSize === null ? t(`suppliers.offer.packInvalid.${ln.unit_type}`) : null} />
          : each(ln.known.pack_size),
        ...(costs
          ? [
              <>
                <Cell {...cell} column="cost" value={costText(ln, exponent)} label={label("orders.packCost")} error={invalid && !v.costValid ? t("orders.costInvalid", { example: amountExample(exponent) }) : null} />
                {v.costValid && v.cost === null && <span className="line-note line-note--warn">{t("orders.costMissing")}</span>}
              </>,
              v.cost === null ? "—" : lineTotal(v) === null ? "—" : money(lineTotal(v)),
            ]
          : []),
        <button
          type="button"
          className="btn"
          aria-label={t("orders.removeNamed", { name: name(ln) })}
          onClick={() => {
            linesTitle.current?.focus(); // this button goes
            edit((d) => ({ ...d, lines: d.lines.filter((x) => x.product_id !== ln.product_id) }));
          }}
        >
          {t("orders.remove")}
        </button>,
      ],
    };
  });
  const unsaved = invalid !== null && (draft.supplier_id === "" || !values.every((v) => isValid(v, costs)));

  return (
    <>
      {leaving.question}
      <form
        ref={form}
        noValidate
        aria-label={t("orders.details")}
        onSubmit={(e: FormEvent) => {
          e.preventDefault();
          submit();
        }}
      >
        {/* A new order moves on to its own page once it is saved: nothing can be typed until then. */}
        <fieldset className="plain" disabled={save.isPending && base === null}>
          {newer && dirty && <p role="status" className="banner banner--warning">{t("orders.newer")}</p>}
          <div className="card section">
            <Field
              label={t("orders.supplier")}
              hint={draft.lines.length > 0 ? t("orders.supplierFixed") : undefined}
              error={invalid?.supplier && draft.supplier_id === "" ? t("orders.supplierNeeded") : undefined}
            >
              {(p) => (
                <select
                  {...p}
                  value={draft.supplier_id}
                  disabled={draft.lines.length > 0 || save.isPending}
                  onChange={(e) => edit((d) => ({ ...d, supplier_id: e.target.value }))}
                >
                  <option value="">{t("supply.chooseSupplier")}</option>
                  {!supplier && supplierName && <option value={draft.supplier_id}>{supplierName}</option>}
                  {choices.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
                </select>
              )}
            </Field>
            {suppliers.isError && <p role="alert" className="form-error">{apiErrorText(suppliers.error)}</p>}
            {inactive && <p className="form-error">{t("orders.supplierInactive")}</p>}
            <Field label={t("orders.expected")} hint={t("orders.expectedHint")}>
              {(p) => <input {...p} type="date" value={draft.expected_date} onChange={(e) => edit((d) => ({ ...d, expected_date: e.target.value }))} />}
            </Field>
            <Field label={t("orders.notes")} hint={t("orders.notesHint")}>
              {(p) => <textarea {...p} dir="auto" rows={2} maxLength={1000} value={draft.notes} onChange={(e) => edit((d) => ({ ...d, notes: e.target.value }))} />}
            </Field>
          </div>

          <section aria-labelledby="order-lines" className="section section--wide">
            <h2 id="order-lines" ref={linesTitle} tabIndex={-1}>{t("orders.products")}</h2>
            {rows.length === 0 && <p>{t(draft.supplier_id ? "orders.noLines" : "orders.supplierFirst")}</p>}
            {rows.length > 0 && <StackTable columns={columns} rows={rows} />}
            {costs && rows.length > 0 && (
              <p className="order-total">
                {t("orders.total")}: <strong>{total === null ? t("orders.costMissing") : money(total)}</strong>
                {total === null && <small className="line-note">{t("orders.totalMissing")}</small>}
              </p>
            )}
            {draft.supplier_id && <AddProduct key={draft.supplier_id} supplier={{ id: draft.supplier_id, name: supplierName }} onAdd={addLine} />}
          </section>

        </fieldset>
        {unsaved && <p role="alert" className="form-error">{t("orders.checkFields")}</p>}
        {failure && <p role="alert" className="form-error">{failureText(failure)}</p>}
        {save.isSuccess && !dirty && <p role="status">{t("orders.saved")}</p>}
        <div className="toolbar">
          <button type="submit" className={sendable && !dirty ? "btn" : "btn btn--primary"} disabled={save.isPending || (base !== null && !dirty)}>
            {t("orders.save")}
          </button>
          {sendable && (
            <button type="button" className={dirty ? "btn" : "btn btn--primary"} disabled={save.isPending} onClick={send}>
              {t(dirty ? "orders.saveAndSend" : "orders.send.open")}
            </button>
          )}
        </div>
      </form>
      {base && <OrderActions order={newer ? order : base} dirty={dirty} onChanged={onStored} onProblem={onProblem} />}
      {sending && base && <SendDialog order={base} draft={{ mark, reread }} onClose={() => setSending(false)} />}
    </>
  );
}
