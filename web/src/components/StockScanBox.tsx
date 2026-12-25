import { useEffect, useRef, useState, type FormEvent, type RefObject } from "react";
import { useTranslation } from "react-i18next";
import { ApiError, apiFetch } from "../api/client";
import type { components } from "../api/schema";
import { onSessionExpired } from "../api/queryClient";
import { useAuth } from "../app/auth";
import { ProductPicker } from "../features/promotions/ProductPicker";
import { apiErrorText } from "../lib/errors";
import { isUnknownOutcome } from "../lib/outcome";
import { useMounted } from "../lib/useMounted";

type Scan = components["schemas"]["StockScan"];
/** A product found by a code, or picked by name (then nothing is known but the product). */
export type Scanned = Omit<Scan, "source" | "track_expiry"> & { source: Scan["source"] | "name"; track_expiry: boolean | null };

const dialogOpen = () => document.querySelector('[role="dialog"]') !== null;
const editable = (el: Element | null) =>
  el instanceof HTMLTextAreaElement || el instanceof HTMLSelectElement ||
  (el instanceof HTMLInputElement && !["checkbox", "radio", "button"].includes(el.type));

/**
 * Where the scanner's keystrokes land in the stockroom: goods-in, returns to suppliers, counts.
 * It takes the focus whenever nothing else has it, and also the first key of a scan made while a
 * button has it: the scanner's Enter must never press that button again. Scans are looked up and
 * reported in the order they were made. (The till has its own box and queue.)
 *
 * The keyboard of a phone would cover half the page at every scan, so it opens only on a tap.
 */
export function StockScanBox({ onScan, inputRef }: { onScan: (found: Scanned) => void; inputRef?: RefObject<HTMLInputElement | null> }) {
  const { t } = useTranslation();
  const { can } = useAuth();
  const own = useRef<HTMLInputElement>(null);
  const input = inputRef ?? own;
  const mounted = useMounted();
  const report = useRef(onScan);
  report.current = onScan;
  const last = useRef<Promise<void>>(Promise.resolve());
  /** Codes found before still work without a connection. Never stored. */
  const known = useRef(new Map<string, Scan>());
  const [text, setText] = useState("");
  const [typing, setTyping] = useState(false);
  const [looking, setLooking] = useState(0);
  const [problem, setProblem] = useState<string | null>(null);
  const [searching, setSearching] = useState(false);

  useEffect(() => {
    const take = () => {
      if (!dialogOpen() && (document.activeElement === document.body || document.activeElement === null)) input.current?.focus();
    };
    take();
    const key = (e: KeyboardEvent) => {
      if (e.key.length !== 1 || e.key === " " || e.ctrlKey || e.metaKey || e.altKey) return;
      if (!dialogOpen() && !editable(document.activeElement)) input.current?.focus(); // the key lands there
    };
    const observer = new MutationObserver(take); // dialogs come and go on <body>
    observer.observe(document.body, { childList: true });
    document.addEventListener("keydown", key, true);
    return () => {
      observer.disconnect();
      document.removeEventListener("keydown", key, true);
    };
  }, [input]);

  async function look(code: string): Promise<void> {
    let found: Scan | undefined;
    let failed: string | null = null;
    try {
      found = await apiFetch<Scan>("/api/stock/scan", { method: "POST", json: { code }, signal: AbortSignal.timeout(15_000) });
      known.current.set(code, found);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) return onSessionExpired();
      if (isUnknownOutcome(e)) {
        found = known.current.get(code);
        if (!found) failed = t("scanBox.offline", { code });
      } else if (e instanceof ApiError && e.code === "unknown_barcode") {
        failed = t("scanBox.unknown", { code });
        if (mounted.current && can("catalogue.view")) setSearching(true);
      } else failed = apiErrorText(e);
    }
    if (!mounted.current) return;
    setLooking((n) => n - 1);
    setProblem(failed);
    if (found) {
      setSearching(false);
      report.current(found);
    }
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    const code = text.trim();
    setText("");
    setTyping(false);
    if (!code) return;
    setProblem(null);
    setLooking((n) => n + 1);
    last.current = last.current.then(() => look(code));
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
      <p role="status" className={problem ? "scan-box__problem" : "form-note"}>{problem ?? (looking > 0 ? t("scanBox.looking") : "")}</p>
      {can("catalogue.view") && !searching && (
        <button type="button" className="btn" onClick={() => setSearching(true)}>{t("scanBox.find")}</button>
      )}
      {searching && (
        <ProductPicker
          label={t("scanBox.search")}
          onPick={(p) => {
            setSearching(false);
            setProblem(null);
            input.current?.focus();
            report.current({ product_id: p.id, sku: p.sku, name: p.name, unit_type: p.unit_type, track_expiry: null, quantity: null, source: "name" });
          }}
        />
      )}
    </div>
  );
}
