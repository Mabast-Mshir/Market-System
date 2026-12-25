import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { useLeaveGuard } from "../../components/LeaveGuard";
import { StockScanBox, type Scanned, type Taken } from "../../components/StockScanBox";
import { apiErrorText } from "../../lib/errors";
import { isUnknownOutcome } from "../../lib/outcome";
import type { Area, LineProduct, PendingEntry } from "../../lib/pendingLines";
import { useScanNote } from "../../lib/scanNote";
import { timeoutSignal } from "../../lib/timeoutSignal";
import { forgetUnsavedWork, isKept, unsavedWork, useUnsavedWork } from "../../lib/unsavedWork";
import { useMounted } from "../../lib/useMounted";
import { usePendingEntries } from "../../lib/usePending";
import { hardlyRight } from "../goods-in/lines";
import { PendingNotice } from "../goods-in/PendingNotice";
import { ALWAYS, READ_MS } from "../goods-in/receiptData";
import { useWords } from "../goods-in/words";
import { baseUnitsText } from "../stock/quantity";
import { countKey, knownEntries, LIST, URL, useOfProduct, useToCount } from "./countData";
import { EntryForm } from "./EntryForm";
import { EntryList } from "./EntryList";
import { addScan, addToTally, AREAS, inAreas, newForm, readCount, scanned, type CountForm, type Tally } from "./entries";
import { useCancel } from "./steps";
import { TakeOutDialog } from "./TakeOutDialog";
import type { Count, ToCount } from "./types";

/** So many of the products still to count are listed at first. */
const FIRST = 6;
/** What was counted by scanning is saved when nothing was scanned for so long: the stock goes on
 *  being sold, and a count that waits gets old. */
export const IDLE_MS = 10_000;

/** What survives a reload, in sessionStorage. */
type KeptWork = { area: Area | null; scanning: boolean; form: CountForm | null; tally: Tally | null; waiting: readonly Scanned[]; open: number };

/**
 * Counting on a phone while the shop is open: where, then scan and say how many. Nothing here tells
 * what the system expects, not even to a manager: whoever counts must not be led by it.
 */
export function Counting({ count, stale, onUnfinished }: { count: Count; stale: boolean; onUnfinished: (what: string) => void }) {
  const { t } = useTranslation();
  const { me } = useAuth();
  const store = me!.store;
  const words = useWords();
  const client = useQueryClient();
  const mounted = useMounted();
  const pending = usePendingEntries(count.id);
  const { queue } = pending;
  const toCount = useToCount(count.id);

  const page = `counts:${count.id}`;
  const [kept] = useState(() => (unsavedWork(me!.id, store.id, page) ?? queue.draft()) as KeptWork | null);
  const [area, setArea] = useState<Area | null>(kept?.area ?? null);
  const [scanning, setScanning] = useState(kept?.scanning ?? false);
  const [form, setForm] = useState<CountForm | null>(kept?.form ?? null);
  const [opened, setOpened] = useState<CountForm | null>(null);
  const [tally, setTally] = useState<Tally | null>(kept?.tally ?? null);
  const [restored, setRestored] = useState(Boolean(kept?.form ?? kept?.tally));
  const [scans, setScans] = useState<readonly Scanned[]>(kept?.waiting ?? []);
  const [looking, setLooking] = useState(0);
  /** Scans that are in the tally or the form by now: a reload must not count them again, and the scan
   *  box takes them off its list only a moment later. */
  const dealt = useRef(new WeakSet<Scanned>());
  const scanNote = useScanNote();
  const [doubted, setDoubted] = useState<{ units: number; product: LineProduct; go: () => void } | null>(null);
  const [said, setSaid] = useState("");
  const [all, setAll] = useState(false);
  const [takingOut, setTakingOut] = useState<LineProduct | null>(null);
  const [finishing, setFinishing] = useState(false);
  const [notYet, setNotYet] = useState(false);
  const scanner = useRef<HTMLInputElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (kept) forgetUnsavedWork();
  }, []);

  const current = form?.product ?? tally?.product;
  const of = useOfProduct(count.id, current?.id);
  const areas = current ? inAreas(current.id, of.data ?? knownEntries(client, count.id, current.id), pending.lines) : null;

  const typed = form !== null && JSON.stringify(form) !== JSON.stringify(opened);
  const formOpen = form !== null && (typed || form.scans > 0);
  const unsaved = formOpen || tally !== null || scans.length > 0 || looking > 0;
  const unfinished = [
    ...(formOpen || tally ? [t("goodsIn.notSavedYet", { name: words.name(current!) })] : []),
    ...(scans.length > 0 || looking > 0 ? [scanNote(scans, looking)] : []),
  ].join(" ");
  useEffect(() => onUnfinished(unfinished), [unfinished]);
  const leaving = useLeaveGuard(unsaved, unfinished);
  const work: KeptWork | null = area ? { area, scanning, form: formOpen ? form : null, tally, waiting: scans.filter((s) => !dealt.current.has(s)), open: looking } : null;
  useUnsavedWork(work ? { userId: me!.id, storeId: store.id, page, value: work } : null);
  const stored = JSON.stringify(work);
  useEffect(() => queue.keepDraft(JSON.parse(stored)), [queue, stored]);
  useEffect(
    () => () => {
      if (!isKept(page)) queue.keepDraft(null); // left on purpose; a reload does not come by here
    },
    [queue, page],
  );
  // What came too late for a review is wanted again now that the count is open.
  const refusedThen = pending.lines.filter((l) => l.problem?.code === "count_not_open").map((l) => l.id).join();
  useEffect(() => {
    for (const id of refusedThen.split(",").filter(Boolean)) queue.keepMine(id);
  }, [queue, refusedThen]);

  const shown = form ? `${form.product.id} ${form.area}` : undefined;
  useEffect(() => {
    if (shown !== undefined) panel.current?.scrollIntoView?.({ block: "nearest" });
  }, [shown]);

  function open(next: CountForm, say = "") {
    setSaid(say);
    setRestored(false);
    setForm(next);
    setOpened(next);
  }
  /** The box is ready for the next scan. */
  function ready() {
    setForm(null);
    setRestored(false);
    scanner.current?.focus();
  }
  const saidOf = (product: LineProduct, units: number, at: Area) =>
    t("counts.savedNow", { name: words.name(product), quantity: words.amount(units, product.unit_type), area: t(`counts.areas.${at}`) });
  /** Nothing but the size of the number is judged: anything else would tell what the system expects. */
  const doubtful = (units: number, product: LineProduct) => hardlyRight(units, product.unit_type, null);

  /** Another product was scanned, or none for a while: what was scanned of this one goes out as one entry. */
  function saveTally(done: Tally): string {
    queue.addChecks(queue.put(done.product, { product_id: done.product.id, area: area!, quantity: done.units }), done.memory);
    setTally(null);
    setRestored(false);
    const say = saidOf(done.product, done.units, area!);
    setSaid(say);
    return say;
  }
  /** Only a person can say that a code from memory, or a very large number, is right. */
  const savesItself = (done: Tally) => done.memory.length === 0 && !doubtful(done.units, done.product);
  const idle = tally !== null && savesItself(tally) ? tally : null;
  const latest = useRef(saveTally);
  latest.current = saveTally;
  useEffect(() => {
    if (!idle) return;
    const timer = setTimeout(() => latest.current(idle), IDLE_MS);
    return () => clearTimeout(timer);
  }, [idle]);
  const saveTallyAsked = (done: Tally) => {
    const go = () => {
      saveTally(done);
      scanner.current?.focus();
    };
    if (doubtful(done.units, done.product)) setDoubted({ units: done.units, product: done.product, go });
    else go();
  };

  /** One scan, in its turn. */
  function take(found: Scanned): Taken {
    const product: LineProduct = { id: found.product_id, name: found.name, unit_type: found.unit_type, track_expiry: null };
    const name = words.name(product);
    const wait = (other: LineProduct) => ({ wait: t("scanBox.waitingFor", { name, other: words.name(other) }) });
    if (area === null) return { wait: t("counts.whereFirst") };
    let say = "";
    if (form?.product.id === product.id) {
      if (found.source === "name") return true; // it is open
      const next = addScan(form, found);
      if (!next && product.unit_type === "weight" && form.count.trim() === "") {
        setSaid(t("scanBox.waitingWeight", { name })); // the same bag, still to be weighed
        return true;
      }
      if (!next) return wait(product);
      if (!typed) setOpened(next);
      setForm(next);
      const units = readCount(next);
      setSaid(typeof units === "number" ? t("goodsIn.again.added", { name, quantity: words.amount(units, product.unit_type) }) : "");
      return true;
    }
    if (form) {
      // Saved without a question only if scans alone filled it, and there is nothing to ask.
      const units = readCount(form);
      const nothingYet = of.isSuccess && areas![form.area].entries.length === 0;
      const complete = !typed && form.counted && form.memory.length === 0 && typeof units === "number" && !doubtful(units, form.product) && nothingYet;
      const untouched = !typed && form.scans === 0;
      if (!complete && !untouched) return wait(form.product);
      if (complete) {
        queue.put(form.product, { product_id: form.product.id, area: form.area, quantity: units });
        say = saidOf(form.product, units, form.area);
      }
    }
    if (tally && tally.product.id !== product.id) {
      if (!savesItself(tally)) return wait(tally.product);
      say = saveTally(tally);
    }
    const one = scanning && found.source !== "name" ? scanned(found, product) : null;
    if (one !== null) {
      setForm(null);
      setRestored(false);
      setTally((now) => addToTally(now?.product.id === product.id ? now : null, product, found, one));
      if (!say) setSaid("");
      return true;
    }
    if (tally && tally.product.id === product.id) say = saveTally(tally); // it is typed now
    const empty = newForm(product, area);
    open(found.source === "name" ? empty : (addScan(empty, found) ?? { ...empty, scans: 1 }), say);
    return true;
  }

  function save(units: number, replace: boolean) {
    const { product, area: at, memory } = form!;
    const go = () => {
      const entries = areas![at].entries;
      const values = { product_id: product.id, area: at, quantity: units };
      if (!replace) queue.addChecks(queue.put(product, values), memory);
      else {
        // What never left this browser is simply given up.
        const unsent = pending.lines.filter((l) => entries.some((e) => e.id === l.id) && !l.maybeStored);
        for (const l of unsent) queue.discard(l.id);
        const replaces = entries.filter((e) => !unsent.some((l) => l.id === e.id)).map((e) => e.id);
        for (const e of entries) queue.dropChecks(e.id);
        queue.addChecks(queue.put(product, { ...values, replaces }), memory);
      }
      setSaid(saidOf(product, units, at));
      ready();
    };
    if (doubtful(units, product)) setDoubted({ units, product, go });
    else go();
  }

  /** From the list: also for the area the clerk is not in, which the form then says. */
  function countAgain(product: LineProduct, at: Area, refused: PendingEntry | null) {
    if (refused) queue.discard(refused.id);
    open(newForm(product, at, { again: true, count: refused ? baseUnitsText(refused.values.quantity, product.unit_type) : "" }));
  }
  function choose(next: Area) {
    if (next === area) return scanner.current?.focus();
    if (tally) saveTally(tally); // it was counted where the clerk was until now
    setArea(next);
    setNotYet(false);
    if (form && !form.again) {
      setForm({ ...form, area: next });
      setOpened((o) => o && { ...o, area: next });
    }
  }

  const finish = useMutation({
    ...ALWAYS,
    mutationFn: () => apiFetch<Count>(`${URL}/${count.id}/to-review`, { method: "POST", signal: timeoutSignal(READ_MS) }),
    onSuccess: (now) => {
      client.setQueryData(countKey(count.id), now);
      void client.invalidateQueries({ queryKey: LIST });
    },
    onError: () => void client.invalidateQueries({ queryKey: countKey(count.id) }),
  });
  const cancel = useCancel(count.id);
  const [cancelling, setCancelling] = useState(false);

  // An entry on its way counts already.
  const has = (id: string) => pending.lines.some((l) => l.product.id === id && !l.problem);
  const waiting = (toCount.data ?? []).filter((p) => !p.counted && !has(p.product_id)).sort((a, b) => Number(b.again) - Number(a.again));
  const total = toCount.data?.length ?? 0;
  const blocked = pending.lines.length > 0 || pending.checks.length > 0;
  const pick = (p: ToCount) => {
    if (area === null) return setSaid(t("counts.whereFirst"));
    const taken = take({ product_id: p.product_id, sku: p.sku, name: p.name, unit_type: p.unit_type, track_expiry: null, quantity: null, source: "name" });
    if (taken !== true) setSaid("wait" in taken ? taken.wait : taken.refused);
  };

  return (
    <>
      {stale && <p role="status" className="form-note">{t("goodsIn.stale")}</p>}
      {area === null && <p className="count-tip">{t("counts.tip")}</p>}
      <PendingNotice pending={pending} />
      {pending.late.map((l) => (
        <div key={l.id} role="status" className="banner banner--warning banner__line">
          <span>{t("counts.late", { name: words.name(l.product), quantity: words.amount(l.values.quantity, l.product.unit_type), minutes: l.minutes })}</span>
          <button type="button" className="btn" disabled={unsaved} onClick={() => { queue.lateSeen([l.id]); countAgain(l.product, l.values.area, null); }}>{t("counts.again")}</button>
          <button type="button" className="btn" onClick={() => queue.lateSeen([l.id])}>{t("counts.notSold")}</button>
        </div>
      ))}

      <div className="area-choice" role="radiogroup" aria-labelledby="where">
        <strong id="where">{t(area === null ? "counts.whereAreYou" : "counts.youCount")}</strong>
        {AREAS.map((a) => (
          <label key={a} className="area-choice__option">
            <input type="radio" name="area" checked={area === a} onChange={() => choose(a)} />
            <span aria-hidden="true">{area === a ? "✓" : ""}</span> {t(`counts.areas.${a}`)}
          </label>
        ))}
      </div>

      {area !== null && (
        <div className="receive">
          <StockScanBox
            take={(found) => {
              const taken = take(found);
              if (taken === true) dealt.current.add(found);
              return taken;
            }}
            inputRef={scanner}
            initial={kept?.waiting}
            lost={kept?.open}
            onWaiting={(waits, n) => {
              setScans(waits);
              setLooking(n);
            }}
            snapshot={() => () => setForm(form)}
            stillTyping={(field) => !panel.current?.contains(field)}
          />
          <label className="check count-scanning">
            <input
              type="checkbox"
              checked={scanning}
              onChange={(e) => {
                setScanning(e.target.checked);
                if (tally && savesItself(tally)) saveTally(tally);
                scanner.current?.focus();
              }}
            />
            <span>{t("counts.scanning")}<small className="line-note">{t("counts.scanningHint")}</small></span>
          </label>
          <p role="status" className="receive__said">{said}</p>
          <div ref={panel}>
            {restored && (form || tally) && <p role="status" className="banner banner--warning">{t("counts.restored")}</p>}
            {form && areas && (
              <EntryForm
                key={shown}
                form={form}
                onForm={(change) => setForm((now) => now && change(now))}
                areas={areas}
                asking={of.isPending && of.isFetching}
                unasked={of.isError}
                onSave={save}
                onClose={() => {
                  setSaid("");
                  ready();
                }}
              />
            )}
            {tally && areas && (
              <section className="line-form tally" aria-label={words.name(tally.product)}>
                <h2><bdi>{words.name(tally.product)}</bdi></h2>
                <p className="line-form__hint"><strong>{t(`counts.at.${area}`)}</strong></p>
                {tally.memory.length > 0 && <p className="line-note line-note--warn">{t("scanBox.memory")}</p>}
                <p className="tally__units" aria-live="polite">{words.amount(tally.units, tally.product.unit_type)}</p>
                {areas[area].entries.length > 0 && <p className="form-note">{t("counts.addsTo", { quantity: words.amount(areas[area].units, tally.product.unit_type) })}</p>}
                <div className="row-actions">
                  <button type="button" className="btn btn--primary btn--tall" onClick={() => saveTallyAsked(tally)}>{t("counts.saveNow")}</button>
                  <button
                    type="button"
                    className="btn btn--tall"
                    onClick={() => {
                      const units = tally.units - tally.last;
                      setTally(units > 0 ? { ...tally, units, last: Math.min(tally.last, units) } : null);
                      setSaid("");
                    }}
                  >
                    {t("counts.takeBack", { quantity: words.amount(tally.last, tally.product.unit_type) })}
                  </button>
                </div>
              </section>
            )}
          </div>
        </div>
      )}

      {!form && !tally && total > 0 && (
        <section aria-labelledby="still-to-count" className="receive__part">
          <h2 id="still-to-count">{t("counts.stillToCount")}</h2>
          {waiting.length === 0 ? <p>✓ {t("counts.allCounted")}</p> : (
            <>
              <p className="form-note">{count.scope === "negative" ? t("counts.leftOf", { count: waiting.length, total }) : t("counts.countAgainHint")}</p>
              <ul className="found">
                {(all ? waiting : waiting.slice(0, FIRST)).map((p) => (
                  <li key={p.product_id}>
                    <button type="button" className="btn" onClick={() => pick(p)}>
                      <strong dir="auto">{words.name(p)}</strong>
                      <small><bdi dir="ltr">{p.sku}</bdi>{p.again && <> · {t("counts.again")}</>}</small>
                    </button>
                  </li>
                ))}
              </ul>
              {!all && waiting.length > FIRST && <p><button type="button" className="btn" onClick={() => setAll(true)}>{t("goodsIn.showAll", { count: waiting.length })}</button></p>}
            </>
          )}
        </section>
      )}
      {toCount.isError && <p role="alert" className="form-error">{apiErrorText(toCount.error)}</p>}

      <EntryList countId={count.id} live busy={unsaved} onAgain={countAgain} onTakeOut={setTakingOut} />

      {area !== null && <p className="count-tip">{t("counts.tip")}</p>}
      <div className="toolbar">
        <button
          type="button"
          className="btn btn--primary btn--tall"
          disabled={finish.isPending || blocked}
          onClick={() => {
            setNotYet(unsaved);
            if (!unsaved) setFinishing(true);
          }}
        >
          {t(finish.isPending ? "counts.finishing" : "counts.finish")}
        </button>
      </div>
      {blocked && <p className="form-note">{t(pending.lines.length > 0 ? "counts.finishWait" : "counts.finishChecks")}</p>}
      {notYet && unsaved && <p role="alert" className="form-error">{unfinished}</p>}
      {finish.isError && !finish.isPending && <p role="alert" className="form-error">{isUnknownOutcome(finish.error) ? t("counts.noAnswer") : apiErrorText(finish.error)}</p>}
      <p><button type="button" className="btn" disabled={cancel.isPending} onClick={() => setCancelling(true)}>{t("counts.cancel")}</button></p>
      {cancel.isError && !cancel.isPending && <p role="alert" className="form-error">{isUnknownOutcome(cancel.error) ? t("counts.noAnswer") : apiErrorText(cancel.error)}</p>}

      {doubted && (
        <ConfirmDialog
          title={t("goodsIn.sure.title", { quantity: words.amount(doubted.units, doubted.product.unit_type) })}
          message={t("counts.sureMany", { name: words.name(doubted.product) })}
          confirm={t("goodsIn.sure.yes")}
          onConfirm={doubted.go}
          onClose={() => setDoubted(null)}
        />
      )}
      {takingOut && (
        <TakeOutDialog
          countId={count.id}
          product={takingOut}
          onDone={() => {
            if (!mounted.current) return;
            setSaid(t("counts.takenOut", { name: words.name(takingOut) }));
            if (form?.product.id === takingOut.id) setForm(null);
            if (tally?.product.id === takingOut.id) setTally(null);
            setTakingOut(null);
          }}
          onClose={() => setTakingOut(null)}
        />
      )}
      {finishing && (
        <ConfirmDialog
          title={t("counts.finish")}
          message={[...(waiting.length > 0 ? [t("counts.finishLeft", { count: waiting.length })] : []), t("counts.finishText")].join(" ")}
          confirm={t("counts.finishYes")}
          onConfirm={() => finish.mutate()}
          onClose={() => setFinishing(false)}
        />
      )}
      {cancelling && (
        <ConfirmDialog title={t("counts.cancel")} message={t("counts.cancelText")} confirm={t("counts.cancel")} onConfirm={() => cancel.mutate()} onClose={() => setCancelling(false)} />
      )}
      {leaving.question}
    </>
  );
}
