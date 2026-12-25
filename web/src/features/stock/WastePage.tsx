import { useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { useLocation, useNavigate } from "react-router-dom";
import { apiFetch } from "../../api/client";
import type { components } from "../../api/schema";
import { useAuth } from "../../app/auth";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { Field } from "../../components/Field";
import { useLeaveGuard } from "../../components/LeaveGuard";
import { StockScanBox, type Scanned, type Taken } from "../../components/StockScanBox";
import { alreadyRecorded } from "../../lib/alreadyRecorded";
import { apiErrorText } from "../../lib/errors";
import { useFocusInvalid } from "../../lib/focus";
import { recheck, type Remembered } from "../../lib/knownCodes";
import { useScanNote } from "../../lib/scanNote";
import { timeoutSignal } from "../../lib/timeoutSignal";
import { forgetUnsavedWork, unsavedWork, useUnsavedWork } from "../../lib/unsavedWork";
import { useMounted } from "../../lib/useMounted";
import { hardlyRight, looksScanned, remember } from "../goods-in/lines";
import { useWords } from "../goods-in/words";
import type { UnitType } from "../products/types";
import { businessDayAt } from "../reports/storeTime";
import { inDigits, inWords, WASTE } from "./expiry";
import { MAX_DELTA } from "./permissions";
import { baseUnitsText, parseBaseUnits } from "./quantity";
import type { Adjustment } from "./stockAdjustKey";
import type { BalancePage } from "./types";
import { useAdjustment } from "./useAdjustment";
import { NO_WHY, reasonOf, WasteReason, type WasteKind, type Why } from "./WasteReason";

type Batch = components["schemas"]["OpenBatchOut"];
/** The stock page sends one along in the history entry. */
export type WasteProduct = { id: string; sku: string; name: Record<string, string>; unit_type: UnitType };
type Draft = {
  product: WasteProduct;
  quantity: string;
  why: Why;
  /** null: not said yet; "": the clerk is not sure. */
  batch: string | null;
  /** The date has to be said (again), whatever is known of the batches by now: the one that was
   *  chosen had too little left. */
  asked: boolean;
  /** Codes of it that only this browser says the meaning of, and what the server says instead. */
  memory: Remembered[];
  differs: string[];
};
type Done = { key: string; product: WasteProduct; units: number; kind: WasteKind; date: string | null; again: boolean };
type Kept = { draft: Draft | null; unsure: Adjustment | null; done: readonly Done[]; lost: number };

const READ_MS = 15_000;
/** The list of what was recorded stays short. */
const SHOWN = 10;
const read = <T,>(path: string) => apiFetch<T>(path, { signal: timeoutSignal(READ_MS) });
const READING = { staleTime: 0, retry: false, networkMode: "always", refetchOnReconnect: true } as const;

const opened = (product: WasteProduct, over: Partial<Draft> = {}): Draft => ({
  product, quantity: "", why: NO_WHY, batch: null, asked: false, memory: [], differs: [], ...over,
});

/** Broken or expired goods found in the shop: scan, count, say which date is on them, record. */
export function WastePage() {
  const { t, i18n } = useTranslation();
  const { me, can } = useAuth();
  const store = me!.store;
  const lang = i18n.resolvedLanguage ?? "en";
  const words = useWords();
  const scanNote = useScanNote();
  const mounted = useMounted();
  const dates = useId();
  const [kept] = useState(() => unsavedWork(me!.id, store.id, WASTE) as Kept | null);
  useEffect(() => {
    if (kept) forgetUnsavedWork();
  }, [kept]);
  const { state, pathname } = useLocation();
  const navigate = useNavigate();
  const [draft, setDraft] = useState<Draft | null>(() => {
    const product = (state as { product?: WasteProduct } | null)?.product;
    return kept?.draft ?? (product ? opened(product) : null);
  });
  useEffect(() => {
    if (state) void navigate(pathname, { replace: true, state: null }); // going back must not open it again
  }, []);
  const [done, setDone] = useState<readonly Done[]>(kept?.done ?? []);
  const [said, setSaid] = useState("");
  const [tried, setTried] = useState<object | null>(null);
  const [doubt, setDoubt] = useState<{ title: string; text: string; body: Adjustment } | null>(null);
  const [scans, setScans] = useState<{ waiting: readonly Scanned[]; open: number }>({ waiting: [], open: 0 });
  /** The clerk mostly records several of one kind: the next one starts with the last one's words. */
  const last = useRef<Why>(NO_WHY);
  const refusal = useRef<HTMLParagraphElement>(null);
  const [rereading, setRereading] = useState(false);
  const form = useRef<HTMLFormElement>(null);
  const scanner = useRef<HTMLInputElement>(null);
  useFocusInvalid(form, tried);

  const productId = draft?.product.id;
  const batches = useQuery({
    queryKey: ["stock", "batches", productId],
    queryFn: () => read<Batch[]>(`/api/supplier-returns/batches/${productId}`),
    enabled: productId !== undefined,
    ...READING,
  });
  const stock = useQuery({
    queryKey: ["stock", "of", productId],
    queryFn: () => read<BalancePage>(`/api/stock?product_id=${productId}`),
    enabled: productId !== undefined && can("stock.view"),
    ...READING,
  });
  const open = batches.data ?? [];
  /** Null while it is being counted, or not to be seen. */
  const inStock = stock.data?.items[0]?.quantity ?? null;

  const edit = (change: Partial<Draft>) => {
    setTried(null);
    adjustment.reset(); // what the server said was about something else
    setDraft((d) => d && { ...d, ...change });
  };
  const adjustment = useAdjustment({
    before: kept?.unsure,
    onRecorded: ({ replayed_at }, body) => {
      const { product, why } = draft!;
      const kind = body.movement_type as WasteKind;
      const units = -body.quantity_delta;
      last.current = why;
      const what = t(`waste.done.${kind}`, { name: words.name(product), quantity: words.amount(units, product.unit_type) });
      setSaid(replayed_at ? `${what} ${alreadyRecorded(replayed_at, store.timezone)}` : what);
      const date = open.find((b) => b.id === body.batch_id)?.expiry_date ?? null;
      setDone((all) => [{ key: crypto.randomUUID(), product, units, kind, date, again: replayed_at != null }, ...all].slice(0, SHOWN));
      setDraft(null);
      setTried(null);
      scanner.current?.focus();
    },
  });
  const { unsure, isPending, short } = adjustment;
  useEffect(() => {
    if (short === null) return;
    // The batch may be gone from the list by now, so this is said beside the button.
    setDraft((d) => d && { ...d, batch: null, asked: true });
    refusal.current?.focus();
  }, [adjustment.error]);

  /** What was found without a connection is asked about again before anything is recorded. */
  const verify = useMutation({
    networkMode: "always",
    mutationFn: async ({ memory }: { memory: Remembered[]; body: Adjustment }) => {
      const differs: string[] = [];
      for (const code of memory) {
        const other = await recheck(code);
        if (other) differs.push(words.codeNow(code, other.now));
      }
      return differs;
    },
    onSuccess: (differs, { memory, body }) => {
      if (!mounted.current) return;
      edit({ differs, memory: differs.length > 0 ? memory : [] });
      if (differs.length === 0) ask(body);
    },
  });
  const busy = isPending || verify.isPending || rereading;

  const note = scanNote(scans.waiting, scans.open);
  const what = [
    ...(draft && unsure ? [t("waste.maybe", { name: words.name(draft.product), quantity: words.amount(-unsure.quantity_delta, draft.product.unit_type) })] : []),
    ...(draft && !unsure ? [t("goodsIn.notSavedYet", { name: words.name(draft.product) })] : []),
    note,
  ].join(" ").trim();
  const leaving = useLeaveGuard(what !== "", what);
  useUnsavedWork(what !== "" ? { userId: me!.id, storeId: store.id, page: WASTE, value: { draft, unsure, done, lost: scans.waiting.length + scans.open } satisfies Kept } : null);

  function take(found: Scanned): Taken {
    const name = words.name(found);
    if (busy) return { wait: t("waste.busy", { name }) };
    if (unsure) return { wait: t("waste.first", { name }) };
    const units = found.source === "name" ? null : found.quantity;
    if (!draft) {
      setTried(null); // what was just recorded stays in words above the form
      adjustment.reset();
      verify.reset();
      setDraft(opened(
        { id: found.product_id, sku: found.sku, name: found.name, unit_type: found.unit_type },
        { quantity: units === null ? "" : baseUnitsText(units, found.unit_type), why: last.current, memory: remember([], found) },
      ));
      return true;
    }
    const other = { wait: t("scanBox.waitingFor", { name, other: words.name(draft.product) }) };
    if (draft.product.id !== found.product_id) return other;
    if (found.source === "name") return true; // it is open
    const has = draft.quantity.trim() === "" ? 0 : parseBaseUnits(draft.quantity, draft.product.unit_type);
    if (units === null && has === 0) {
      setSaid(t("scanBox.waitingWeight", { name })); // the same bag, still to be weighed
      return true;
    }
    if (units === null || has === null) return other;
    edit({ quantity: baseUnitsText(has + units, found.unit_type), memory: remember(draft.memory, found) });
    setSaid(t("goodsIn.again.added", { name, quantity: words.amount(has + units, found.unit_type) }));
    return true;
  }

  /** The chosen batch may have been sold out since. */
  const batch = draft?.batch === "" || open.some((b) => b.id === draft?.batch) ? draft!.batch : null;
  /** Never recorded without a date unless there is none, or the clerk is not sure. */
  const askDate = open.length > 0 || batches.isError || draft?.asked === true || (draft !== null && draft.batch !== null);
  /** Counted by the shop's business day, as the expiry list does. */
  const today = businessDayAt(new Date(), store.timezone, store.business_day_cutoff ?? "04:00");
  const early = (open.find((b) => b.id === batch)?.expiry_date ?? "") >= today;
  const reason = draft ? reasonOf(draft.why, store, early) : "";
  const units = !draft || looksScanned(draft.quantity) ? null : parseBaseUnits(draft.quantity, draft.product.unit_type);
  const faults = {
    quantity: units === null || units < 1 || units > MAX_DELTA,
    batch: askDate && batch === null,
    reason: reason === "",
  };
  const shown: Partial<typeof faults> = tried ? faults : {};
  /** Until it is known whether to ask for a date, and what is in stock. */
  const reading = batches.isPending || (stock.isPending && stock.isFetching);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!draft) return;
    if (unsure) return adjustment.send(unsure);
    const { batch: undated, ...others } = faults;
    if (Object.values(others).some(Boolean)) return setTried({});
    if (undated) {
      if (!batches.isError) return setTried({});
      // The dates could not be read before: once more, now that they are needed.
      setRereading(true);
      const again = await batches.refetch();
      if (!mounted.current) return;
      setRereading(false);
      if (draft.asked || draft.batch !== null || !again.isSuccess || again.data.length > 0) return setTried({});
    }
    const body: Adjustment = {
      product_id: draft.product.id, movement_type: draft.why.kind!, quantity_delta: -units!, reason,
      ...(batch ? { batch_id: batch } : {}),
    };
    if (draft.memory.length > 0) verify.mutate({ memory: draft.memory, body });
    else ask(body);
  }
  /** There is no undo: a number that can hardly be right is asked about. */
  function ask(body: Adjustment) {
    const { product } = draft!;
    const thrown = -body.quantity_delta;
    const more = inStock !== null && thrown > inStock;
    if (!more && !hardlyRight(thrown, product.unit_type, inStock)) return adjustment.send(body);
    const name = words.name(product);
    setDoubt({
      title: t("goodsIn.sure.title", { quantity: words.amount(thrown, product.unit_type) }),
      text: more ? t("waste.moreThanStock", { name, stock: words.amount(inStock, product.unit_type) }) : t("waste.many", { name }),
      body,
    });
  }
  const close = () => {
    setDraft(null);
    setSaid("");
    scanner.current?.focus();
  };

  return (
    <section aria-labelledby="waste-title" className="receive">
      <h1 id="waste-title">{t("waste.title")}</h1>
      {kept?.draft && draft && <p role="status" className="banner banner--warning">{t("waste.restored")}</p>}
      <StockScanBox take={take} inputRef={scanner} lost={kept?.lost} onWaiting={(waiting, open) => setScans({ waiting, open })} />
      <p role="status" className="receive__said">{said}</p>

      {draft && (
        <form ref={form} className="line-form" onSubmit={submit} noValidate aria-labelledby="waste-product">
          <h2 id="waste-product"><bdi>{words.name(draft.product)}</bdi></h2>
          <p className="line-form__hint form-note"><bdi dir="ltr">{draft.product.sku}</bdi></p>
          {draft.memory.length > 0 && draft.differs.length === 0 && <p className="line-note line-note--warn">{t("scanBox.memory")}</p>}
          {draft.differs.map((text) => <p key={text} role="alert" className="line-note line-note--warn">⚠ {text}</p>)}
          {draft.differs.length > 0 && <button type="button" className="btn" onClick={() => edit({ memory: [], differs: [] })}>{t("waste.right")}</button>}
          <fieldset className="plain" disabled={unsure !== null || busy}>
            <Field
              label={t(`waste.quantity.${draft.product.unit_type}`)}
              error={shown.quantity ? (looksScanned(draft.quantity) ? t("goodsIn.form.barcode") : t(`supplierReturns.quantityInvalid.${draft.product.unit_type}`)) : undefined}
            >
              {(p) => (
                <input {...p} dir="ltr" inputMode={draft.product.unit_type === "weight" ? "decimal" : "numeric"} autoComplete="off" value={draft.quantity}
                  onChange={(e) => edit({ quantity: e.target.value })} />
              )}
            </Field>
            <WasteReason value={draft.why} tried={tried !== null} onChange={(why) => edit({ why })} />
            {batches.isError && (
              <p role="alert" className="form-error">
                {t("waste.datesFailed")} <button type="button" className="btn" onClick={() => void batches.refetch()}>{t("orders.tryAgain")}</button>
              </p>
            )}
            {askDate && (
              <fieldset className="plain choice choice--list" aria-describedby={`${dates}-note`}>
                <legend>{t("waste.which")}</legend>
                {[...open, null].map((b) => (
                  <label key={b?.id ?? ""} className="choice__option">
                    <input type="radio" name={dates} aria-invalid={shown.batch || undefined} checked={batch === (b?.id ?? "")} onChange={() => edit({ batch: b?.id ?? "" })} />
                    {b === null ? t("waste.notSure") : (
                      <span>
                        <strong><bdi dir="ltr" className="whole">{inDigits(b.expiry_date)}</bdi></strong> · {inWords(b.expiry_date, lang)}
                        {b.lot_code && <> · {t("goodsIn.lot")} <bdi>{b.lot_code}</bdi></>}
                        {b.quantity_remaining !== null && <> · {t("expiry.left", { left: words.amount(b.quantity_remaining, draft.product.unit_type) })}</>}
                      </span>
                    )}
                  </label>
                ))}
                <span id={`${dates}-note`} className="field__error">{shown.batch && t("waste.whichNeeded")}</span>
              </fieldset>
            )}
          </fieldset>
          {unsure && !isPending && <p role="alert" className="form-error">{t("waste.unsure")}</p>}
          {!unsure && !busy && (verify.error ?? (short === null ? adjustment.error : null)) && <p role="alert" className="form-error">{apiErrorText(verify.error ?? adjustment.error)}</p>}
          {short !== null && !busy && (
            <p ref={refusal} role="alert" tabIndex={-1} className="form-error">
              {short === 0 ? t("waste.batchGone") : t("waste.batchShort", { left: words.amount(short, draft.product.unit_type) })}
            </p>
          )}
          <div className="toolbar line-form__end">
            <button type="submit" className="btn btn--primary btn--tall" disabled={busy || (reading && !unsure)}>
              {t(busy ? "waste.recording" : unsure ? "waste.sendAgain" : "waste.record")}
            </button>
            {!unsure && <button type="button" className="btn btn--tall" disabled={busy} onClick={close}>{t("waste.discard")}</button>}
          </div>
        </form>
      )}

      {done.length > 0 && (
        <section aria-labelledby="waste-done" className="receive__part">
          <h2 id="waste-done">{t("waste.visit")}</h2>
          <ul className="plain-list waste-done">
            {done.map((d) => (
              <li key={d.key}>
                <strong dir="auto">{words.name(d.product)}</strong> · {words.amount(d.units, d.product.unit_type)} · {t(`stock.type.${d.kind}`)}
                {d.date && <> · <bdi dir="ltr">{inDigits(d.date)}</bdi></>}
                {d.again && <small className="line-note">{t("waste.again")}</small>}
              </li>
            ))}
          </ul>
        </section>
      )}
      {doubt && (
        <ConfirmDialog title={doubt.title} message={doubt.text} confirm={t("goodsIn.sure.plainYes")} onConfirm={() => adjustment.send(doubt.body)} onClose={() => setDoubt(null)} />
      )}
      {leaving.question}
    </section>
  );
}
