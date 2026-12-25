import { useEffect, useRef, useState, type FormEvent, type RefObject } from "react";
import { useTranslation } from "react-i18next";
import { ApiError } from "../api/client";
import type { components } from "../api/schema";
import { onSessionExpired } from "../api/queryClient";
import { useAuth } from "../app/auth";
import { displayName } from "../features/products/types";
import { ProductPicker } from "../features/promotions/ProductPicker";
import { toAscii } from "../features/stock/quantity";
import { apiErrorText } from "../lib/errors";
import { lookUp, notAsked } from "../lib/knownCodes";
import { isUnknownOutcome } from "../lib/outcome";
import { editable, listenForScans } from "../lib/scanBurst";
import type { Moment } from "../lib/moment";
import { useMounted } from "../lib/useMounted";

type Scan = components["schemas"]["StockScan"];
/** An entry of a count that had no answer yet. */
export type Waiting = { id: string; product_id: string; area: string };
/** A product found by a code, or picked by name (then nothing is known but the product). */
export type Scanned = Omit<Scan, "source" | "track_expiry"> & { source: Scan["source"] | "name"; track_expiry: boolean | null;
  /** Where and when it was scanned, and what was waiting then, if the page wants to know (`stamp`). */
  stamp?: { area: string; when: Moment; waiting?: readonly Waiting[] };
  /** The code, if the server could not be asked and only this browser says what it means. */
  memory?: string;
};
/** What the page did with a scan: took it, cannot yet (and why), or will not. */
export type Taken = true | { wait: string } | { refused: string };

/** Nothing opens or moves until the keys have been quiet for so long. A code may stall. */
const QUIET_MS = 250;
const STALL_MS = 500;
const dialogOpen = () => document.querySelector('[role="dialog"]') !== null;

/**
 * Where scans go in the stockroom: goods-in, returns to suppliers, counts. A scanner is heard
 * wherever the focus is (scanBurst.ts). The scans are looked up one after the other and given to
 * the page in that order, one at a time; the first one the page cannot take holds up the rest, by
 * name. Every scan ends in something to see. (The till has its own box and queue.)
 *
 * The box has the focus whenever nothing else has it. The keyboard of a phone would cover half the
 * page at every scan, so it opens only on a tap.
 */
export function StockScanBox({ take, stamp, inputRef, snapshot, stillTyping, initial, lost = 0, onWaiting }: {
  /** Called again after every change of the page while it answers `wait`. */
  take: (found: Scanned) => Taken;
  /** Asked when something is scanned; `take` gets the answer, however long that waits. */
  stamp?: () => Scanned["stamp"];
  inputRef?: RefObject<HTMLInputElement | null>;
  /** Called at a first key: what it returns puts the page back if a scan began there. */
  snapshot?: () => () => void;
  /** Whether the focused field is one that a taken scan must not take the focus from. */
  stillTyping?: (field: Element) => boolean;
  /** Scans that were waiting before the page was loaded again. */
  initial?: readonly Scanned[];
  /** How many scans a reload lost, because they were not looked up yet. */
  lost?: number;
  /** What would be lost with this page: products the page has not taken, and the number of scans
   *  that are still looked up, or whose failure nobody could see yet behind a dialog. */
  onWaiting?: (waiting: readonly Scanned[], open: number) => void;
}) {
  const { t } = useTranslation();
  const { me, can } = useAuth();
  const own = useRef<HTMLInputElement>(null);
  const input = inputRef ?? own;
  const mounted = useMounted();
  const last = useRef<Promise<void>>(Promise.resolve());
  const quietAt = useRef(-Infinity);
  /** Scans the page has dealt with: this may be called again before the list is shorter. */
  const done = useRef(new WeakSet<Scanned>());
  const [text, setText] = useState("");
  const [typing, setTyping] = useState(false);
  const [looking, setLooking] = useState(0);
  const [found, setFound] = useState<readonly Scanned[]>(initial ?? []);
  const [waits, setWaits] = useState<string | null>(null);
  const [problems, setProblems] = useState<readonly { text: string; seen: boolean }[]>(() => (lost > 0 ? [{ text: t("scanBox.lost", { count: lost }), seen: true }] : []));
  const [searching, setSearching] = useState(false);
  const name = (scan: Scanned) => displayName(scan.name, me!.store.default_locale);

  const tell = (text: string) => setProblems((all) => [...all, { text, seen: !dialogOpen() }]);

  /** Gives the page the first scan, if this is a moment to open something. */
  function give() {
    if (found.length === 0) return setWaits(null);
    const [first] = found;
    if (dialogOpen() || done.current.has(first)) return;
    const wait = quietAt.current - performance.now();
    if (wait > 0) return void setTimeout(() => mounted.current && latest.current.give(), wait + 5);
    const field = document.activeElement;
    if (text !== "" || (editable(field) && field !== input.current && stillTyping?.(field))) {
      return setWaits(t("scanBox.waitingTyping", { name: name(first) }));
    }
    const taken = take(first);
    if (taken !== true && "wait" in taken) return setWaits(taken.wait);
    if (taken !== true) tell(taken.refused);
    done.current.add(first);
    setWaits(null);
    setSearching(false);
    setFound((all) => all.filter((scan) => scan !== first)); // the next one after the page has changed
  }
  function push(raw: string) {
    const code = toAscii(raw.trim());
    if (!code) return;
    setLooking((n) => n + 1);
    const at = stamp?.();
    last.current = last.current.then(() => look(code, at));
  }
  const latest = useRef({ give, push, snapshot });
  latest.current = { give, push, snapshot };
  // The page may be able to take it after any change.
  useEffect(() => latest.current.give());
  const open = looking + problems.filter((p) => !p.seen).length;
  useEffect(() => onWaiting?.(found, open), [found, open]);

  useEffect(() => {
    const settle = () => {
      if (!dialogOpen() && (document.activeElement === document.body || document.activeElement === null)) input.current?.focus();
      if (!dialogOpen()) setProblems((all) => (all.some((p) => !p.seen) ? all.map((p) => ({ ...p, seen: true })) : all));
      latest.current.give();
    };
    settle();
    const quiet = listenForScans((code) => latest.current.push(code), {
      box: () => input.current,
      begin: () => latest.current.snapshot?.(),
      onKey: (e) => {
        // The key lands in the box, and a button that has the focus is not pressed again.
        if (e.key !== " " && !dialogOpen() && !editable(document.activeElement)) input.current?.focus();
        quietAt.current = performance.now() + (document.activeElement === input.current ? QUIET_MS : STALL_MS);
      },
    });
    const left = () => setTimeout(() => mounted.current && latest.current.give(), 0);
    const observer = new MutationObserver(settle); // dialogs come and go on <body>
    observer.observe(document.body, { childList: true });
    document.addEventListener("focusout", left);
    return () => {
      quiet();
      observer.disconnect();
      document.removeEventListener("focusout", left);
    };
  }, [input]);

  async function look(code: string, at: Scanned["stamp"]): Promise<void> {
    if (!mounted.current) return; // the session ended with an earlier one
    let scan: Scanned | undefined;
    let failed: string | null = null;
    try {
      const found = await lookUp(`${me!.id} ${me!.store.id}`, code);
      scan = found.memory ? { ...found.scan, memory: code } : found.scan;
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) return onSessionExpired();
      if (!(e instanceof ApiError) || isUnknownOutcome(e)) {
        failed = t(notAsked(e) ? "scanBox.offline" : "scanBox.failed", { code });
      } else if (e.code === "unknown_barcode") {
        failed = t("scanBox.unknown", { code });
        if (mounted.current && can("catalogue.view")) setSearching(true);
      } else failed = `${code}: ${apiErrorText(e)}`;
    }
    if (!mounted.current) return;
    setLooking((n) => n - 1);
    if (failed) tell(failed);
    // An object of its own: the same code may wait twice.
    if (scan) setFound((all) => [...all, { ...scan, ...(at ? { stamp: at } : {}) }]);
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    const code = input.current?.value ?? text; // all of it, also what was scanned a moment ago
    setText("");
    setTyping(false);
    push(code);
  }

  return (
    <div className="scan-box">
      <form onSubmit={submit} className="field">
        <label htmlFor="stock-scan">{t("scanBox.label")}</label>
        <input
          id="stock-scan"
          ref={input}
          type="text"
          dir="ltr"
          autoComplete="off"
          autoCapitalize="none"
          spellCheck={false}
          enterKeyHint="search"
          inputMode={typing ? "text" : "none"}
          placeholder={t("scanBox.hint")}
          value={text}
          onPointerDown={() => setTyping(true)}
          onBlur={() => setTyping(false)}
          onChange={(e) => setText(e.target.value)}
        />
      </form>
      <div role="status" className="scan-box__said">
        {looking > 0 && <p className="form-note">{t("scanBox.looking")}</p>}
        {waits && <p className="scan-box__waits">{waits}</p>}
        {waits && found.length > 1 && <p className="form-note">{t("scanBox.alsoWaiting", { names: found.slice(1).map(name).join(", ") })}</p>}
        {problems.map((problem, i) => <p key={i} className="scan-box__problem">{problem.text}</p>)}
      </div>
      <div className="row-actions">
        {problems.length > 0 && (
          <button type="button" className="btn" onClick={() => { setProblems([]); input.current?.focus(); }}>{t("scanBox.dismiss")}</button>
        )}
        {can("catalogue.view") && !searching && (
          <button type="button" className="btn" onClick={() => setSearching(true)}>{t("scanBox.find")}</button>
        )}
      </div>
      {searching && (
        <ProductPicker
          label={t("scanBox.search")}
          onPick={(p) => {
            setSearching(false);
            input.current?.focus();
            setFound((all) => [...all, { product_id: p.id, sku: p.sku, name: p.name, unit_type: p.unit_type, track_expiry: null, quantity: null, source: "name", ...(stamp ? { stamp: stamp() } : {}) }]);
          }}
        />
      )}
    </div>
  );
}
