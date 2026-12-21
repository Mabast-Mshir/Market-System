import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { ApiError, ApprovalCancelled } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { apiErrorText } from "../../lib/errors";
import { BasketView } from "./BasketView";
import { SuspendDialog, VoidBasketDialog } from "./BasketDialogs";
import { OverrideDialog } from "./OverrideDialog";
import { ProductSearchDialog } from "./ProductSearchDialog";
import { QuantityDialog } from "./QuantityDialog";
import { ScanInput } from "./ScanInput";
import { SuspendedList } from "./SuspendedList";
import { UnknownBarcodePrompt } from "./UnknownBarcodePrompt";
import { useBasket } from "./useBasket";
import { useScanQueue } from "./useScanQueue";
import { useTillSession } from "./useTillSession";
import { WeightDialog } from "./WeightDialog";

type Panel = "search" | "quantity" | "override" | "suspend" | "resume" | "voidBasket";
type Prompt =
  | { kind: "unknown"; code: string }
  | { kind: "weight"; productId: string }
  | { kind: "message"; text: string };

// Keys Task 15 will take over (pay, returns, no-sale): swallowed so the browser does not act on them.
const RESERVED = /^F([1-9]|1[0-2])$/;

/** The selling screen: scan, basket, and the function-key actions. Money and totals come from the server only. */
export function SellScreen() {
  const { t } = useTranslation();
  const { locked } = useTillSession();
  const api = useBasket();
  const { basket } = api;
  const [panel, setPanel] = useState<Panel | null>(null);
  const [prompt, setPrompt] = useState<Prompt | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const resolvePrompt = useRef<(() => void) | null>(null);

  const lines = basket?.lines ?? [];
  const live = useMemo(() => lines.filter((l) => l.voided_at === null), [lines]);
  const selected = live.find((l) => l.id === selectedId) ?? live[live.length - 1] ?? null;

  // A line was added or taken: the selection follows the newest live line again.
  const lineCount = lines.length;
  useEffect(() => setSelectedId(null), [lineCount]);

  // ---- scanning ----------------------------------------------------------------------
  const closePrompt = useCallback(() => {
    setPrompt(null);
    resolvePrompt.current?.();
    resolvePrompt.current = null;
  }, []);
  useEffect(() => () => resolvePrompt.current?.(), []);

  const queue = useScanQueue({
    locked,
    send: (code) => api.scan.mutateAsync(code),
    onUnknownOutcome: () => {
      void api.refetch();
      setNotice(t("till.sell.unsure"));
    },
    onFailure: (code, err) =>
      new Promise<void>((resolve) => {
        resolvePrompt.current = resolve;
        const details = (err instanceof ApiError ? err.details : null) as { code?: string; product_id?: string } | null;
        if (err instanceof ApiError && err.code === "unknown_barcode") setPrompt({ kind: "unknown", code: details?.code ?? code });
        else if (err instanceof ApiError && err.code === "weight_required" && details?.product_id) setPrompt({ kind: "weight", productId: details.product_id });
        else if (err instanceof ApiError && err.code === "no_price") setPrompt({ kind: "message", text: t("till.sell.noPrice") });
        else setPrompt({ kind: "message", text: apiErrorText(err) });
      }),
  });

  function onScan(code: string) {
    setNotice(null);
    queue.push(code);
  }

  async function run(action: () => Promise<unknown>) {
    setNotice(null);
    try {
      await action();
    } catch (err) {
      if (err instanceof ApprovalCancelled || (err instanceof ApiError && err.status === 401)) return;
      setNotice(apiErrorText(err));
    }
  }

  const voidSelected = () => selected && run(() => api.voidLine.mutateAsync({ lineId: selected.id }));
  const open = (p: Panel, needsLine = false) => {
    if (needsLine && !selected) return;
    setPanel(p);
  };

  // ---- keyboard ----------------------------------------------------------------------
  const keyHandler = useRef<(e: KeyboardEvent) => void>(() => {});
  keyHandler.current = (e) => {
    if (document.querySelector('[role="dialog"]') || e.ctrlKey || e.altKey || e.metaKey) return; // dialogs own the keyboard (Escape included)
    if (e.key === "ArrowUp" || e.key === "ArrowDown") {
      e.preventDefault();
      if (live.length === 0) return;
      const at = Math.max(0, live.findIndex((l) => l.id === selected?.id));
      const next = Math.min(live.length - 1, Math.max(0, at + (e.key === "ArrowDown" ? 1 : -1)));
      setSelectedId(live[next].id);
      return;
    }
    if (e.key === "F10" || !RESERVED.test(e.key)) return; // F10 belongs to the cash movement dialog
    e.preventDefault(); // never let F5 reload or F11 go fullscreen under the cashier
    if (e.key === "F2") open("search");
    else if (e.key === "F3") open("quantity", true);
    else if (e.key === "F4") void voidSelected();
    else if (e.key === "F6") open("override", true);
    else if (e.key === "F7") open("suspend");
    else if (e.key === "F8") open("resume");
  };
  useEffect(() => {
    const on = (e: KeyboardEvent) => keyHandler.current(e);
    document.addEventListener("keydown", on);
    return () => document.removeEventListener("keydown", on);
  }, []);

  const closePanel = () => setPanel(null);
  const addProduct = (productId: string, quantity: number) => api.addProduct.mutateAsync({ productId, quantity });

  return (
    <section className="sell" aria-label={t("till.sell.title")}>
      <ScanInput onScan={onScan} />
      <p role="status" aria-label={t("till.sell.notice")} className={notice ? "sell-notice" : "sell-notice sell-notice--empty"}>
        {notice}
      </p>
      {queue.waiting > 0 && <p className="sell-waiting">{t("till.sell.waiting", { n: queue.waiting })}</p>}
      {api.error && !basket && <p role="alert" className="form-error">{apiErrorText(api.error)}</p>}
      <BasketView basket={basket} selectedId={selected?.id ?? null} onSelect={setSelectedId} />
      <div className="toolbar sell-actions">
        <button type="button" className="btn till-btn" aria-keyshortcuts="F2" onClick={() => open("search")}>
          {t("till.keys.search")} <kbd dir="ltr" aria-hidden="true">F2</kbd>
        </button>
        <button type="button" className="btn till-btn" aria-keyshortcuts="F3" disabled={!selected} onClick={() => open("quantity", true)}>
          {t("till.keys.quantity")} <kbd dir="ltr" aria-hidden="true">F3</kbd>
        </button>
        <button type="button" className="btn till-btn" aria-keyshortcuts="F4" disabled={!selected} onClick={() => void voidSelected()}>
          {t("till.keys.voidLine")} <kbd dir="ltr" aria-hidden="true">F4</kbd>
        </button>
        <button type="button" className="btn till-btn" aria-keyshortcuts="F6" disabled={!selected} onClick={() => open("override", true)}>
          {t("till.keys.priceOverride")} <kbd dir="ltr" aria-hidden="true">F6</kbd>
        </button>
        <button type="button" className="btn till-btn" aria-keyshortcuts="F7" disabled={live.length === 0} onClick={() => open("suspend")}>
          {t("till.keys.suspend")} <kbd dir="ltr" aria-hidden="true">F7</kbd>
        </button>
        <button type="button" className="btn till-btn" aria-keyshortcuts="F8" onClick={() => open("resume")}>
          {t("till.keys.resume")} <kbd dir="ltr" aria-hidden="true">F8</kbd>
        </button>
        <button type="button" className="btn till-btn" disabled={live.length === 0} onClick={() => open("voidBasket")}>
          {t("till.sell.voidBasket.open")}
        </button>
      </div>

      {panel === "search" && <ProductSearchDialog onAdd={addProduct} onClose={closePanel} />}
      {panel === "quantity" && selected && (
        <QuantityDialog line={selected} onSubmit={(quantity) => api.setQuantity.mutateAsync({ lineId: selected.id, quantity })} onClose={closePanel} />
      )}
      {panel === "override" && selected && (
        <OverrideDialog
          line={selected}
          onSubmit={(unitPriceMinor, reason) => api.override.mutateAsync({ lineId: selected.id, unitPriceMinor, reason })}
          onClose={closePanel}
        />
      )}
      {panel === "suspend" && <SuspendDialog onConfirm={() => api.suspend.mutateAsync()} onClose={closePanel} />}
      {panel === "resume" && <SuspendedList onResume={(id) => api.resume.mutateAsync(id)} onClose={closePanel} />}
      {panel === "voidBasket" && (
        <VoidBasketDialog onSubmit={(reason) => api.voidBasket.mutateAsync({ reason })} onClose={closePanel} />
      )}

      {prompt?.kind === "unknown" && (
        <UnknownBarcodePrompt
          code={prompt.code}
          onAdd={addProduct}
          onSupervisor={() => {
            setNotice(t("till.sell.unknown.supervisorNote", { code: prompt.code }));
            closePrompt();
          }}
          onClose={closePrompt}
        />
      )}
      {prompt?.kind === "weight" && (
        <WeightDialog onSubmit={async (grams) => { await addProduct(prompt.productId, grams); closePrompt(); }} onClose={closePrompt} />
      )}
      {prompt?.kind === "message" && (
        <Dialog title={t("till.sell.cannotSell")} onClose={closePrompt}>
          <div className="till-dialog">
            <p>{prompt.text}</p>
            <div className="toolbar">
              <button type="button" data-autofocus className="btn btn--primary till-btn" onClick={closePrompt}>{t("till.sell.ok")}</button>
            </div>
          </div>
        </Dialog>
      )}
    </section>
  );
}
