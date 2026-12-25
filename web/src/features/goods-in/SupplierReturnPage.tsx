import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import { ApiError, apiFetch } from "../../api/client";
import type { components } from "../../api/schema";
import { useAuth } from "../../app/auth";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { useLeaveGuard } from "../../components/LeaveGuard";
import { StackTable } from "../../components/StackTable";
import { StockScanBox, type Scanned, type Taken } from "../../components/StockScanBox";
import { alreadyRecorded } from "../../lib/alreadyRecorded";
import { formatUnitCost } from "../../lib/cost";
import { apiErrorText } from "../../lib/errors";
import { useFocusInvalid } from "../../lib/focus";
import { amountExample, parseMoney } from "../../lib/format";
import { recheck, type Remembered } from "../../lib/knownCodes";
import { isSettled, isUnknownOutcome } from "../../lib/outcome";
import { useFormKeys } from "../../lib/requestKeys";
import { forgetUnsavedWork, unsavedWork, useUnsavedWork } from "../../lib/unsavedWork";
import { useScanNote } from "../../lib/scanNote";
import { timeoutSignal } from "../../lib/timeoutSignal";
import { useMounted } from "../../lib/useMounted";
import type { UnitType } from "../products/types";
import { sendKeyed } from "../purchasing/orderKeys";
import { MAX_DELTA } from "../stock/permissions";
import { baseUnitsText, parseBaseUnits, toAscii } from "../stock/quantity";
import { useAllSuppliers } from "../suppliers/useAllSuppliers";
import { supplierReturnKeys } from "./keys";
import { hardlyRight, looksScanned, remember } from "./lines";
import { ReturnBadge } from "./ReturnBadge";
import { ALWAYS, read as readPage, WRITE_MS } from "./receiptData";
import { useWords } from "./words";

type Schemas = components["schemas"];
type Return = Schemas["SupplierReturnOut"];
type Made = Schemas["SupplierReturnMadeOut"];
type Batch = Schemas["OpenBatchOut"];
type Body = Omit<Schemas["SupplierReturnIn"], "idempotency_key" | "allow_negative"> & { allow_negative?: true };

type LineDraft = { key: string; product_id: string; sku: string; name: Record<string, string>; unit_type: UnitType; quantity: string; reason: string; batch_id: string;
  /** Codes of it that only this browser says the meaning of, and what the server says instead. */
  memory: Remembered[]; differs: string[];
};
type Draft = { supplier_id: string; lines: LineDraft[]; credit_note: string; credit: string; notes: string };
const EMPTY: Draft = { supplier_id: "", lines: [], credit_note: "", credit: "", notes: "" };
const PAGE = "supplier-return:new";

const detailKey = (id: string) => ["supplier-returns", "detail", id];
type Over = { product_id: string; balance: number; quantity: number }[];

/** What a line can be taken from; most products have no dates, and then nothing is asked. */
function BatchCell({ line, label, short, onChange }: { line: LineDraft; label: string; short: number | null; onChange: (id: string) => void }) {
  const { t } = useTranslation();
  const words = useWords();
  const batches = useQuery({
    queryKey: ["supplier-returns", "batches", line.product_id],
    queryFn: () => readPage<Batch[]>(`/api/supplier-returns/batches/${line.product_id}`),
    staleTime: 0,
    ...ALWAYS,
  });
  if (batches.isError) return <button type="button" className="btn" onClick={() => void batches.refetch()}>{t("orders.tryAgain")}</button>;
  if (!batches.data?.length) return <>—</>;
  return (
    <>
      <select className="cell-input cell-input--batch" aria-label={label} aria-invalid={short !== null || undefined} value={line.batch_id} onChange={(e) => onChange(e.target.value)}>
        <option value="">{t("supplierReturns.anyBatch")}</option>
        {batches.data.map((b) => (
          <option key={b.id} value={b.id}>
            {[words.day(b.expiry_date), b.lot_code, b.quantity_remaining !== null && t("supplierReturns.left", { left: words.amount(b.quantity_remaining, line.unit_type) })].filter(Boolean).join(" · ")}
          </option>
        ))}
      </select>
      {short !== null && <span className="field__error">{t("supplierReturns.batchShort", { left: words.amount(short, line.unit_type) })}</span>}
    </>
  );
}

function NewReturn() {
  const { t } = useTranslation();
  const { me, can } = useAuth();
  const store = me!.store;
  const exponent = store.currency_exponent;
  const costs = can("costs.view");
  const words = useWords();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const keys = useFormKeys(supplierReturnKeys);
  const mounted = useMounted();
  const suppliers = useAllSuppliers();
  const [kept] = useState(() => unsavedWork(me!.id, store.id, PAGE) as { draft: Draft; lost: number; unsure: Body | null } | null);
  const restored = kept?.draft;
  const scanNote = useScanNote();
  const [scans, setScans] = useState<{ waiting: readonly Scanned[]; open: number }>({ waiting: [], open: 0 });
  /** Scans that are not in the list yet, in words. */
  const note = scanNote(scans.waiting, scans.open);
  const latestNote = useRef(note);
  latestNote.current = note;
  const [early, setEarly] = useState(false);
  useEffect(() => {
    if (kept) forgetUnsavedWork();
  }, [kept]);
  const [draft, setDraft] = useState<Draft>(restored ?? EMPTY);
  const [said, setSaid] = useState("");
  const [tried, setTried] = useState<object | null>(null);
  const [asking, setAsking] = useState(false);
  const [over, setOver] = useState<{ body: Body; products: Over } | null>(null);
  /** Sent, and never answered: until it is, exactly this is sent again and nothing can be changed. */
  const [unsure, setUnsure] = useState<Body | null>(kept?.unsure ?? null);
  /** The line whose quantity is asked about. */
  const [doubted, setDoubted] = useState<number | null>(null);
  const [short, setShort] = useState<{ batch: string; left: number } | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const scanner = useRef<HTMLInputElement>(null);
  useFocusInvalid(box, tried);
  const typed = JSON.stringify(draft) !== JSON.stringify(EMPTY);
  const leaving = useLeaveGuard(typed || note !== "", [...(unsure ? [t("supplierReturns.maybe")] : []), note].join(" ").trim());
  useUnsavedWork(typed || note !== "" ? { userId: me!.id, storeId: store.id, page: PAGE, value: { draft, lost: scans.waiting.length + scans.open, unsure } } : null);

  const edit = (change: Partial<Draft>) => {
    setTried(null);
    setShort(null);
    setDraft((d) => ({ ...d, ...change }));
  };
  const editLine = (key: string, change: Partial<LineDraft>) => edit({ lines: draft.lines.map((l) => (l.key === key ? { ...l, ...change } : l)) });

  /** Scanned again, a product is one more of its last line, unless that names a date by now. */
  function add(found: Scanned): Taken {
    if (save.isPending) return { wait: t("supplierReturns.recording", { name: words.name(found) }) };
    if (verify.isPending) return { wait: t("supplierReturns.verifying", { name: words.name(found) }) };
    if (unsure) return { wait: t("supplierReturns.unsure", { name: words.name(found) }) };
    const units = found.source === "name" ? null : found.quantity;
    const open = draft.lines.findLast((l) => l.product_id === found.product_id && l.batch_id === "");
    const has = open && (open.quantity.trim() === "" ? 0 : parseBaseUnits(open.quantity, open.unit_type));
    if (open && units !== null && has != null) {
      const quantity = has + units;
      editLine(open.key, { quantity: baseUnitsText(quantity, open.unit_type), memory: remember(open.memory, found) });
      setSaid(t("goodsIn.again.added", { name: words.name(found), quantity: words.amount(quantity, open.unit_type) }));
      return true;
    }
    // The reason is mostly the same for all: the next line starts with the last one's.
    const line: LineDraft = {
      key: crypto.randomUUID(), product_id: found.product_id, sku: found.sku, name: found.name, unit_type: found.unit_type,
      quantity: units === null ? "" : baseUnitsText(units, found.unit_type),
      reason: draft.lines.at(-1)?.reason ?? "", batch_id: "", memory: remember([], found), differs: [],
    };
    edit({ lines: [...draft.lines, line] });
    setSaid(t("supplierReturns.added", { name: words.name(found) }));
    return true;
  }

  const read = draft.lines.map((l) => {
    const units = looksScanned(l.quantity) ? null : parseBaseUnits(l.quantity, l.unit_type);
    return { quantity: units !== null && units > 0 && units <= MAX_DELTA ? units : null, reason: l.reason.trim() };
  });
  const credit = draft.credit.trim() === "" ? null : parseMoney(toAscii(draft.credit.trim()), exponent);
  const creditOk = draft.credit.trim() === "" || credit !== null;
  const valid = draft.supplier_id !== "" && draft.lines.length > 0 && creditOk && read.every((r) => r.quantity !== null && r.reason !== "");

  const save = useMutation({
    ...ALWAYS,
    mutationFn: (body: Body) =>
      sendKeyed(keys, JSON.stringify([store.id, "return", body]), (idempotency_key) =>
        apiFetch<Made>("/api/supplier-returns", { method: "POST", json: { ...body, idempotency_key }, signal: timeoutSignal(WRITE_MS) })),
    onSuccess: ({ replayed_at, ...made }) => {
      void queryClient.invalidateQueries({ queryKey: ["supplier-returns"] });
      void queryClient.invalidateQueries({ queryKey: ["stock"] });
      if (!mounted.current) return;
      queryClient.setQueryData(detailKey(made.id), made);
      if (leaving.release()) void navigate(`/supplier-returns/${made.id}`, { replace: true, state: { made: true, replayedAt: replayed_at ?? null, missed: latestNote.current } });
    },
    onError: (e, body) => {
      if (mounted.current && isUnknownOutcome(e)) setUnsure(body);
      else if (mounted.current && isSettled(e)) setUnsure(null);
      if (!mounted.current || !(e instanceof ApiError)) return;
      if (e.code === "supplier_return_over_stock") setOver({ body, products: (e.details as { products: Over }).products });
      if (e.code === "batch_short") {
        const { batch_id, remaining } = e.details as { batch_id: string; remaining: number };
        setShort({ batch: batch_id, left: remaining });
        setTried({});
        void queryClient.invalidateQueries({ queryKey: ["supplier-returns", "batches"] });
      }
    },
  });

  const body = (): Body => ({
    supplier_id: draft.supplier_id,
    lines: draft.lines.map((l, i) => ({ product_id: l.product_id, quantity: read[i].quantity!, reason: read[i].reason, ...(l.batch_id ? { batch_id: l.batch_id } : {}) })),
    credit_note_number: draft.credit_note.trim() || null,
    notes: draft.notes.trim() || null,
    ...(costs ? { expected_credit_minor: credit } : {}),
  });
  function submit(e: FormEvent) {
    e.preventDefault();
    save.reset();
    if (unsure) return save.mutate(unsure);
    setEarly(note !== "");
    if (note !== "") return; // it may belong to this return
    if (!valid) return setTried({});
    if (draft.lines.some((l) => l.memory.length > 0)) verify.mutate(draft.lines);
    else ask(0);
  }
  /** Asks about every quantity that can hardly be right, then about the whole. */
  function ask(from: number) {
    const next = read.findIndex((r, i) => i >= from && hardlyRight(r.quantity!, draft.lines[i].unit_type, null));
    if (next === -1) setAsking(true);
    else setDoubted(next);
  }
  /** What was found without a connection is asked about again before it is sent. */
  const verify = useMutation({
    ...ALWAYS,
    mutationFn: async (lines: LineDraft[]) => {
      const answers = new Map<string, string[]>();
      for (const line of lines) {
        const differs: string[] = [];
        for (const code of line.memory) {
          const other = await recheck(code);
          if (other) differs.push(words.codeNow(code, other.now));
        }
        answers.set(line.key, differs);
      }
      return answers;
    },
    onSuccess: (answers) => {
      if (!mounted.current) return;
      const wrong = [...answers.values()].some((d) => d.length > 0);
      setDraft((d) => ({
        ...d,
        lines: d.lines.map((l) => {
          const differs = answers.get(l.key) ?? [];
          return { ...l, differs, memory: differs.length > 0 ? l.memory : [] };
        }),
      }));
      if (!wrong) ask(0);
    },
  });
  const frozen = unsure !== null || save.isPending || verify.isPending;
  const supplierName = suppliers.data?.find((s) => s.id === draft.supplier_id)?.name ?? "";
  const nameOf = (id: string) => draft.lines.find((l) => l.product_id === id)!;
  const failed = save.error && !(save.error instanceof ApiError && ["supplier_return_over_stock", "batch_short"].includes(save.error.code)) ? save.error : null;

  return (
    <div ref={box}>
      <h1>{t("supplierReturns.new")}</h1>
      {restored && <p role="status" className="banner banner--warning">{t("supplierReturns.restored")}</p>}
      {/* The scan box is a form of its own, so this one does not enclose it. */}
      <form onSubmit={submit} noValidate id="return-form" className="receive">
        <fieldset className="plain" disabled={frozen}>
        <Field label={t("supplierReturns.supplier")} error={tried && draft.supplier_id === "" ? t("supplierReturns.supplierNeeded") : undefined}>
          {(p) => (
            <select {...p} value={draft.supplier_id} onChange={(e) => edit({ supplier_id: e.target.value })}>
              <option value="">{t("goodsIn.start.chooseSupplier")}</option>
              {suppliers.data?.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
            </select>
          )}
        </Field>
        </fieldset>
      </form>
      {suppliers.isError && <p role="alert" className="form-error">{apiErrorText(suppliers.error)}</p>}
      <div className="receive">
        <StockScanBox take={add} inputRef={scanner} lost={kept?.lost} onWaiting={(waiting, open) => setScans({ waiting, open })} />
        <p role="status" className="receive__said">{said}</p>
      </div>
      <fieldset className="plain" disabled={frozen}>
        {draft.lines.length === 0 && <p className={tried ? "form-error" : undefined}>{t(tried ? "supplierReturns.linesNeeded" : "supplierReturns.noLines")}</p>}
        {draft.lines.length > 0 && (
          <StackTable
            columns={[
              { label: t("supplierReturns.product") },
              { label: t("supplierReturns.quantityCol") },
              { label: t("supplierReturns.reason") },
              { label: t("supplierReturns.batch") },
              { label: t("app.actions"), hidden: true },
            ]}
            rows={draft.lines.map((l, i) => {
              const name = words.name(l);
              const badQuantity = tried && read[i].quantity === null;
              const badReason = tried && read[i].reason === "";
              return {
                key: l.key,
                cells: [
                  <>
                    <strong dir="auto">{name}</strong> <span dir="ltr">{l.sku}</span>
                    {l.memory.length > 0 && l.differs.length === 0 && <small className="line-note line-note--warn">{t("scanBox.memory")}</small>}
                    {l.differs.map((text) => <small key={text} className="line-note line-note--warn">⚠ {text}</small>)}
                    {l.differs.length > 0 && (
                      <button type="button" className="btn" onClick={() => editLine(l.key, { memory: [], differs: [] })}>{t("scanBox.lineRight")}</button>
                    )}
                  </>,
                  <>
                    <input
                      className="cell-input"
                      form="return-form"
                      dir="ltr"
                      inputMode={l.unit_type === "weight" ? "decimal" : "numeric"}
                      autoComplete="off"
                      aria-label={t("supplierReturns.of", { field: t(`supplierReturns.quantity.${l.unit_type}`), name })}
                      aria-invalid={badQuantity || undefined}
                      value={l.quantity}
                      onChange={(e) => editLine(l.key, { quantity: e.target.value })}
                    />
                    <span aria-hidden="true"> {t(`orders.unit.${l.unit_type}`)}</span>
                    {badQuantity && <span className="field__error">{looksScanned(l.quantity) ? t("goodsIn.form.barcode") : t(`supplierReturns.quantityInvalid.${l.unit_type}`)}</span>}
                  </>,
                  <>
                    <input
                      className="cell-input cell-input--reason"
                      form="return-form"
                      dir="auto"
                      autoComplete="off"
                      maxLength={500}
                      aria-label={t("supplierReturns.of", { field: t("supplierReturns.reason"), name })}
                      aria-invalid={badReason || undefined}
                      value={l.reason}
                      onChange={(e) => editLine(l.key, { reason: e.target.value })}
                    />
                    {badReason && <span className="field__error">{t("supplierReturns.reasonNeeded")}</span>}
                  </>,
                  <BatchCell
                    line={l}
                    label={t("supplierReturns.of", { field: t("supplierReturns.batch"), name })}
                    short={short !== null && short.batch === l.batch_id ? short.left : null}
                    onChange={(batch_id) => editLine(l.key, { batch_id })}
                  />,
                  <button
                    type="button"
                    className="btn"
                    aria-label={t("supplierReturns.removeNamed", { name })}
                    onClick={() => {
                      edit({ lines: draft.lines.filter((x) => x.key !== l.key) });
                      scanner.current?.focus();
                    }}
                  >
                    {t("supplierReturns.remove")}
                  </button>,
                ],
              };
            })}
          />
        )}
      </fieldset>
      <div className="receive">
        <fieldset className="plain" disabled={frozen}>
        <Field label={t("supplierReturns.creditNote")}>
          {(p) => <input {...p} form="return-form" dir="auto" autoComplete="off" maxLength={60} value={draft.credit_note} onChange={(e) => edit({ credit_note: e.target.value })} />}
        </Field>
        {costs && (
          <Field label={t("supplierReturns.expectedCredit")} error={tried && !creditOk ? t("supplierReturns.creditInvalid", { example: amountExample(exponent) }) : undefined}>
            {(p) => <input {...p} form="return-form" dir="ltr" inputMode="decimal" autoComplete="off" value={draft.credit} onChange={(e) => edit({ credit: e.target.value })} />}
          </Field>
        )}
        <Field label={t("supplierReturns.notes")}>
          {(p) => <textarea {...p} form="return-form" dir="auto" rows={2} maxLength={1000} value={draft.notes} onChange={(e) => edit({ notes: e.target.value })} />}
        </Field>
        </fieldset>
        {!unsure && (tried || short) && (!valid || short) && <p role="alert" className="form-error">{t("supplierReturns.checkFields")}</p>}
        {early && note !== "" && <p role="alert" className="form-error">{note}</p>}
        {unsure && !save.isPending && <p role="alert" className="form-error">{t("supplierReturns.maybe")}</p>}
        {(failed ?? verify.error) && !(unsure && isUnknownOutcome(failed)) && <p role="alert" className="form-error">{apiErrorText(failed ?? verify.error)}</p>}
        {verify.isPending && <p role="status" className="form-note">{t("supplierReturns.checking")}</p>}
        <div className="toolbar">
          <button type="submit" form="return-form" className="btn btn--primary" disabled={save.isPending || verify.isPending}>
            {t(unsure ? "supplierReturns.sendAgain" : "supplierReturns.save")}
          </button>
        </div>
      </div>
      {doubted !== null && (
        <ConfirmDialog
          title={t("goodsIn.sure.title", { quantity: words.amount(read[doubted].quantity!, draft.lines[doubted].unit_type) })}
          message={t("goodsIn.sure.many", { name: words.name(draft.lines[doubted]) })}
          confirm={t("goodsIn.sure.plainYes")}
          onConfirm={() => ask(doubted + 1)}
          onClose={() => setDoubted(null)}
        />
      )}
      {asking && (
        <Dialog title={t("supplierReturns.save")} onClose={() => setAsking(false)}>
          <p>{t("supplierReturns.confirmText", { count: new Set(draft.lines.map((l) => l.product_id)).size, supplier: supplierName })}</p>
          <div className="toolbar">
            <button type="button" className="btn btn--primary" onClick={() => {
              setAsking(false);
              save.mutate(body());
            }}>{t("supplierReturns.save")}</button>
            <button type="button" className="btn" data-autofocus onClick={() => setAsking(false)}>{t("app.back")}</button>
          </div>
        </Dialog>
      )}
      {over && (
        <Dialog title={t("supplierReturns.overTitle")} onClose={() => setOver(null)}>
          <p>{t("supplierReturns.overText")}</p>
          <ul>
            {over.products.map((p) => {
              const line = nameOf(p.product_id);
              return <li key={p.product_id}>{t("supplierReturns.overLine", { name: words.name(line), balance: words.amount(p.balance, line.unit_type), quantity: words.amount(p.quantity, line.unit_type) })}</li>;
            })}
          </ul>
          <div className="toolbar">
            <button type="button" className="btn btn--primary" onClick={() => {
              setOver(null);
              save.mutate({ ...over.body, allow_negative: true });
            }}>{t("supplierReturns.overConfirm")}</button>
            <button type="button" className="btn" data-autofocus onClick={() => setOver(null)}>{t("app.back")}</button>
          </div>
        </Dialog>
      )}
      {leaving.question}
    </div>
  );
}

function StoredReturn({ id }: { id: string }) {
  const { t, i18n } = useTranslation();
  const { me, can } = useAuth();
  const store = me!.store;
  const costs = can("costs.view");
  const words = useWords();
  const queryClient = useQueryClient();
  const mounted = useMounted();
  const location = useLocation();
  const navigate = useNavigate();
  const [arrived] = useState(() => location.state as { made?: boolean; replayedAt?: string | null; missed?: string } | null);
  useEffect(() => {
    if (arrived) void navigate(location.pathname, { replace: true, state: null });
  }, []);
  const [asking, setAsking] = useState(false);
  const [reason, setReason] = useState("");
  const [tried, setTried] = useState<object | null>(null);
  const [said, setSaid] = useState<string | null>(null);
  /** Another reason would be another request: it stays until this one is answered. */
  const [unsure, setUnsure] = useState(false);
  const form = useRef<HTMLFormElement>(null);
  const title = useRef<HTMLHeadingElement>(null);
  useFocusInvalid(form, tried);
  const query = useQuery({ queryKey: detailKey(id), queryFn: () => readPage<Return>(`/api/supplier-returns/${id}`), ...ALWAYS });
  const back = query.data;

  // Sent again with the same reason, it answers what was done the first time.
  const undo = useMutation({
    ...ALWAYS,
    mutationFn: (why: string) => apiFetch<Made>(`/api/supplier-returns/${id}/void`, { method: "POST", json: { reason: why }, signal: timeoutSignal(WRITE_MS) }),
    onSuccess: ({ replayed_at, ...now }) => {
      void queryClient.invalidateQueries({ queryKey: ["stock"] });
      void queryClient.invalidateQueries({ queryKey: ["supplier-returns", "list"] });
      if (!mounted.current) return void queryClient.invalidateQueries({ queryKey: detailKey(id) });
      queryClient.setQueryData(detailKey(id), now);
      setAsking(false);
      setSaid(replayed_at ? alreadyRecorded(replayed_at, store.timezone) : null);
      title.current?.focus();
    },
    onError: (e) => {
      if (isUnknownOutcome(e)) return setUnsure(true);
      if (isSettled(e)) setUnsure(false);
      void query.refetch();
    },
  });

  if (!back) {
    return query.isError
      ? <p role="alert" className="form-error">{apiErrorText(query.error)} <button type="button" className="btn" onClick={() => void query.refetch()}>{t("orders.tryAgain")}</button></p>
      : <p role="status" className="center-note">{t("app.loading")}</p>;
  }
  const facts: [string, string | null][] = [
    ["supplier", back.supplier_name],
    ["postedBy", words.by(back.posted_by_name, back.posted_at)],
    ["creditNote", back.credit_note_number],
    ["expectedCredit", back.expected_credit_minor === null ? null : words.money(back.expected_credit_minor)],
    ["notes", back.notes],
    ["voidedBy", back.voided_at && words.by(back.voided_by_name, back.voided_at)],
    ["voidedReason", back.void_reason],
  ];
  return (
    <>
      <h1 ref={title} tabIndex={-1}>{t("supplierReturns.return")} <bdi dir="ltr">{back.number}</bdi> <ReturnBadge status={back.status} /></h1>
      {arrived?.made && back.status === "posted" && (
        <p role="status" className="banner">{arrived.replayedAt ? alreadyRecorded(arrived.replayedAt, store.timezone) : t("supplierReturns.done")}</p>
      )}
      {arrived?.missed && <p role="alert" className="banner banner--warning">{t("supplierReturns.missed", { what: arrived.missed })}</p>}
      {said && <p role="status" className="banner">{said}</p>}
      <dl className="facts">
        {facts.map(([k, v]) => v && <div key={k}><dt>{t(`supplierReturns.${k}`)}</dt><dd dir={k.endsWith("By") ? undefined : "auto"}>{v}</dd></div>)}
      </dl>
      <StackTable
        columns={[
          { label: t("supplierReturns.product") },
          { label: t("supplierReturns.quantityCol"), num: true },
          { label: t("supplierReturns.reason") },
          { label: t("supplierReturns.batch") },
          ...(costs ? [{ label: t("supplierReturns.cost"), num: true }] : []),
        ]}
        rows={back.lines.map((l) => ({
          key: l.id,
          cells: [
            <><strong dir="auto">{words.name(l)}</strong> <span dir="ltr">{l.sku}</span></>,
            <>
              {words.amount(l.quantity, l.unit_type)}
              {l.counted_since && <small className="line-note line-note--warn">{t("goodsIn.posted.counted", { number: l.counted_since.number })}</small>}
            </>,
            <bdi>{l.reason}</bdi>,
            l.expiry_date ? <>{words.day(l.expiry_date)}{l.lot_code && <small className="line-note"><bdi>{l.lot_code}</bdi></small>}</> : "—",
            ...(costs
              ? [l.unit_cost_micro === null
                  ? t("goodsIn.costMissing")
                  : t("goodsIn.costPer", { cost: formatUnitCost(l.unit_cost_micro, l.unit_type, store, i18n.resolvedLanguage ?? "en"), size: words.amount(l.unit_type === "weight" ? 1000 : 1, l.unit_type) })]
              : []),
          ],
        }))}
      />
      {back.status === "posted" && <button type="button" className="btn" onClick={() => setAsking(true)}>{t("supplierReturns.void")}</button>}
      {asking && (
        <Dialog title={t("supplierReturns.void")} onClose={() => setAsking(false)}>
          <p>{t("supplierReturns.voidText")}</p>
          <form
            ref={form}
            noValidate
            onSubmit={(e) => {
              e.preventDefault();
              if (reason.trim() === "") setTried({});
              else undo.mutate(reason.trim());
            }}
          >
            <Field label={t("supplierReturns.voidReason")} error={tried && reason.trim() === "" ? t("errors.reason_required") : undefined}>
              {(p) => <input {...p} data-autofocus disabled={unsure || undo.isPending} dir="auto" autoComplete="off" maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} />}
            </Field>
            {undo.isError && <p role="alert" className="form-error">{isUnknownOutcome(undo.error) ? t("supplierReturns.voidMaybe") : apiErrorText(undo.error)}</p>}
            <div className="toolbar">
              <button type="submit" className="btn btn--primary" disabled={undo.isPending}>{t("supplierReturns.void")}</button>
              <button type="button" className="btn" onClick={() => setAsking(false)}>{t("app.back")}</button>
            </div>
          </form>
        </Dialog>
      )}
    </>
  );
}

/** Goods that go back to a supplier: a new return, or one that was made. */
export function SupplierReturnPage() {
  const { t } = useTranslation();
  const { id } = useParams();
  return (
    <section>
      <p><Link to="/supplier-returns" className="row-link">{t("supplierReturns.back")}</Link></p>
      {id === undefined ? <NewReturn key="new" /> : <StoredReturn key={id} id={id} />}
    </section>
  );
}
