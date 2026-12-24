import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useQueryClient } from "@tanstack/react-query";
import { ApiError, ApprovalCancelled } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { apiErrorText } from "../../lib/errors";
import { maskCode } from "../../lib/mask";
import { BasketView } from "./BasketView";
import { CardLoadDialog } from "./CardLoadDialog";
import { CustomerDialog } from "./CustomerDialog";
import { SuspendDialog, VoidBasketDialog, VoidLineDialog } from "./BasketDialogs";
import { OverrideDialog } from "./OverrideDialog";
import { ProductSearchDialog } from "./ProductSearchDialog";
import { NoSaleDialog } from "./NoSaleDialog";
import { PayScreen } from "./PayScreen";
import { QuantityDialog } from "./QuantityDialog";
import { ReturnsScreen } from "./ReturnsScreen";
import { ScanInput } from "./ScanInput";
import { SuspendedList } from "./SuspendedList";
import { UnknownBarcodePrompt } from "./UnknownBarcodePrompt";
import { printSaleReceipt } from "./checkoutApi";
import { printDoc } from "./printDoc";
import { basketKey, useBasket, type BasketOut } from "./useBasket";
import { isUnknownOutcome } from "../../lib/outcome";
import { useScanQueue } from "./useScanQueue";
import { useTillSession } from "./useTillSession";
import { WeightDialog } from "./WeightDialog";

type PanelKind = "search" | "quantity" | "override" | "voidLine" | "suspend" | "resume" | "voidBasket" | "pay" | "returns" | "noSale" | "customer" | "giftCard";
/** A dialog on screen. Line dialogs are about the line picked when they opened, whatever is selected later. */
type Panel = { kind: PanelKind; lineId?: string; basket?: BasketOut };
type Prompt =
  | { kind: "unknown"; code: string }
  | { kind: "weight"; productId: string; code: string }
  | { kind: "message"; text: string };

// F1-F12 never reach the browser (F5 reload, F11 fullscreen); the ones with no till action just do nothing.
const RESERVED = /^F([1-9]|1[0-2])$/;

/** The selling screen: scan, basket, and the function-key actions. Money and totals come from the server only. */
export function SellScreen() {
  const { t } = useTranslation();
  const { locked } = useTillSession();
  const api = useBasket();
  const { basket } = api;
  const queryClient = useQueryClient();
  const [panel, setPanel] = useState<Panel | null>(null);
  const [prompt, setPrompt] = useState<Prompt | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [unsure, setUnsure] = useState<string[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [lastSaleId, setLastSaleId] = useState<string | null>(null);
  const resolvePrompt = useRef<(() => void) | null>(null);

  const lines = basket?.lines ?? [];
  const live = useMemo(() => lines.filter((l) => l.voided_at === null), [lines]);
  const selected = live.find((l) => l.id === selectedId) ?? live[live.length - 1] ?? null;
  // A basket holding only gift card loads is still a basket: it is paid, parked or voided.
  const empty = live.length === 0 && (basket?.card_loads ?? []).length === 0;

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
    send: async (code) => {
      const before = queryClient.getQueryData<BasketOut | null>(basketKey)?.customer?.id;
      const out = await api.scan.mutateAsync(code);
      // A member card in the scan box attaches the member: say so, as no line appears.
      if (out?.customer && out.customer.id !== before) setNotice(t("till.customer.attachedToast", { name: out.customer.name ?? "" }));
    },
    onUnknownOutcome: (code) => {
      void api.refetch();
      setUnsure((u) => [...u, maskCode(code)]); // it may be a card's code: never held in full
    },
    onFailure: (code, err) =>
      new Promise<void>((resolve) => {
        resolvePrompt.current = resolve;
        const details = (err instanceof ApiError ? err.details : null) as { code?: string; product_id?: string } | null;
        if (err instanceof ApiError && err.code === "unknown_barcode") setPrompt({ kind: "unknown", code: details?.code ?? code });
        else if (err instanceof ApiError && err.code === "weight_required" && details?.product_id) setPrompt({ kind: "weight", productId: details.product_id, code });
        else if (err instanceof ApiError && err.code === "no_price") setPrompt({ kind: "message", text: t("till.sell.noPrice") });
        else setPrompt({ kind: "message", text: apiErrorText(err) });
      }),
  });

  function onScan(code: string) {
    setNotice(null);
    queue.push(code);
  }

  const scansPending = queue.waiting > 0 || queue.busy;
  const open = (kind: PanelKind, needsLine = false) => {
    if (needsLine && !selected) return;
    // These end or hide the basket: never while scans are still on their way to it.
    if (scansPending && (kind === "suspend" || kind === "resume" || kind === "voidBasket" || kind === "pay" || kind === "customer" || kind === "giftCard")) {
      setNotice(t("till.sell.pendingScans"));
      return;
    }
    if (kind === "pay" && (!basket || empty)) return;
    setPanel({ kind, lineId: needsLine ? selected?.id : undefined, basket: kind === "pay" ? basket ?? undefined : undefined });
  };

  // A line dialog whose line was voided or removed elsewhere closes instead of acting on nothing.
  const panelLine = panel?.lineId ? lines.find((l) => l.id === panel.lineId) ?? null : null;
  const panelLost = panel?.lineId !== undefined && (!panelLine || panelLine.voided_at !== null);
  useEffect(() => {
    if (!panelLost) return;
    if (panel?.kind !== "voidLine") setNotice(t("till.sell.lineGone"));
    setPanel(null);
  }, [panelLost, panel?.kind, t]);

  // A reload would silently drop scans that are still queued, or an open basket.
  const guard = scansPending || !empty;
  useEffect(() => {
    if (!guard) return;
    const on = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", on);
    return () => window.removeEventListener("beforeunload", on);
  }, [guard]);

  // ---- keyboard ----------------------------------------------------------------------
  const keyHandler = useRef<(e: KeyboardEvent) => void>(() => {});
  keyHandler.current = (e) => {
    // Function keys never reach the browser (F5 reload, F11 fullscreen), dialog or not; F10 is TillHome's.
    const fkey = e.key !== "F10" && RESERVED.test(e.key);
    if (fkey) e.preventDefault();
    if (document.querySelector('[role="dialog"]') || e.ctrlKey || e.altKey || e.metaKey) return; // dialogs own the keyboard (Escape included)
    if (fkey && e.repeat) return; // a held key must not act twice
    if (e.key === "ArrowUp" || e.key === "ArrowDown") {
      e.preventDefault();
      if (live.length === 0) return;
      const at = Math.max(0, live.findIndex((l) => l.id === selected?.id));
      const next = Math.min(live.length - 1, Math.max(0, at + (e.key === "ArrowDown" ? 1 : -1)));
      setSelectedId(live[next].id);
      return;
    }
    if (!fkey) return;
    if (e.key === "F1") open("giftCard");
    else if (e.key === "F2") open("search");
    else if (e.key === "F3") open("quantity", true);
    else if (e.key === "F4") open("voidLine", true);
    else if (e.key === "F5") open("customer");
    else if (e.key === "F6") open("override", true);
    else if (e.key === "F7") open("suspend");
    else if (e.key === "F8") open("resume");
    else if (e.key === "F9") open("returns");
    else if (e.key === "F11") open("noSale");
    else if (e.key === "F12") open("pay");
  };
  useEffect(() => {
    const on = (e: KeyboardEvent) => keyHandler.current(e);
    document.addEventListener("keydown", on);
    return () => document.removeEventListener("keydown", on);
  }, []);

  const closePanel = () => setPanel(null);
  async function reprintLast() {
    if (!lastSaleId) return;
    try {
      // a reprint opens the drawer: the server asks for a supervisor, unless the cashier may
      printDoc(await printSaleReceipt(lastSaleId));
    } catch (err) {
      if (err instanceof ApprovalCancelled) return;
      if (!(err instanceof ApiError && err.status === 401)) setNotice(apiErrorText(err));
    }
  }
  async function removeCustomer() {
    try {
      await api.detachCustomer.mutateAsync();
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 401)) setNotice(apiErrorText(err));
    }
  }
  async function removeLoad(loadId: string) {
    try {
      await api.voidCardLoad.mutateAsync(loadId);
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 401)) setNotice(apiErrorText(err));
    }
  }
  async function addLoad(code: string, amountMinor: number) {
    try {
      await api.addCardLoad.mutateAsync({ code, amountMinor });
    } catch (err) {
      if (!isUnknownOutcome(err)) throw err;
      // The load may be in the basket: show what is, and let the dialog close so that a second
      // press cannot add it again.
      void api.refetch();
      setNotice(t("till.giftCard.checkBasket"));
    } finally {
      api.addCardLoad.reset(); // drop the code from the mutation's state
    }
  }
  const pending = scansPending ? "sell-pending" : undefined;
  const addProduct = (productId: string, quantity: number) => api.addProduct.mutateAsync({ productId, quantity });

  return (
    <section className="sell" aria-label={t("till.sell.title")}>
      <ScanInput onScan={onScan} />
      <p role="status" aria-label={t("till.sell.notice")} className={notice ? "sell-notice" : "sell-notice sell-notice--empty"}>
        {notice}
      </p>
      {unsure.length > 0 && (
        <div role="alert" aria-label={t("till.sell.unsureTitle")} className="sell-notice sell-notice--alert">
          <ul>
            {unsure.map((c, i) => <li key={i}>{t("till.sell.unsure", { code: c })}</li>)}
          </ul>
          <button type="button" className="btn till-btn" onClick={() => setUnsure([])}>{t("till.sell.dismiss")}</button>
        </div>
      )}
      {queue.waiting > 0 && <p className="sell-waiting">{t("till.sell.waiting", { n: queue.waiting })}</p>}
      {scansPending && <p id="sell-pending" className="sell-waiting">{t("till.sell.pendingScans")}</p>}
      {api.error && !basket && <p role="alert" className="form-error">{apiErrorText(api.error)}</p>}
      <BasketView basket={basket} selectedId={selected?.id ?? null} onSelect={setSelectedId}
        onRemoveCustomer={() => void removeCustomer()} onRemoveLoad={(id) => void removeLoad(id)}
        removeDisabled={scansPending || api.detachCustomer.isPending || api.voidCardLoad.isPending} />
      <div className="toolbar sell-actions">
        <button type="button" className="btn till-btn" aria-keyshortcuts="F1" disabled={scansPending} aria-describedby={pending} onClick={() => open("giftCard")}>
          {t("till.keys.giftCard")} <kbd dir="ltr" aria-hidden="true">F1</kbd>
        </button>
        <button type="button" className="btn till-btn" aria-keyshortcuts="F2" onClick={() => open("search")}>
          {t("till.keys.search")} <kbd dir="ltr" aria-hidden="true">F2</kbd>
        </button>
        <button type="button" className="btn till-btn" aria-keyshortcuts="F3" disabled={!selected} onClick={() => open("quantity", true)}>
          {t("till.keys.quantity")} <kbd dir="ltr" aria-hidden="true">F3</kbd>
        </button>
        <button type="button" className="btn till-btn" aria-keyshortcuts="F4" disabled={!selected} onClick={() => open("voidLine", true)}>
          {t("till.keys.voidLine")} <kbd dir="ltr" aria-hidden="true">F4</kbd>
        </button>
        <button type="button" className="btn till-btn" aria-keyshortcuts="F5" disabled={scansPending} aria-describedby={pending} onClick={() => open("customer")}>
          {t("till.keys.customer")} <kbd dir="ltr" aria-hidden="true">F5</kbd>
        </button>
        <button type="button" className="btn till-btn" aria-keyshortcuts="F6" disabled={!selected} onClick={() => open("override", true)}>
          {t("till.keys.priceOverride")} <kbd dir="ltr" aria-hidden="true">F6</kbd>
        </button>
        <button type="button" className="btn till-btn" aria-keyshortcuts="F7" disabled={empty || scansPending} aria-describedby={pending} onClick={() => open("suspend")}>
          {t("till.keys.suspend")} <kbd dir="ltr" aria-hidden="true">F7</kbd>
        </button>
        <button type="button" className="btn till-btn" aria-keyshortcuts="F8" disabled={scansPending} aria-describedby={pending} onClick={() => open("resume")}>
          {t("till.keys.resume")} <kbd dir="ltr" aria-hidden="true">F8</kbd>
        </button>
        <button type="button" className="btn btn--primary till-btn" aria-keyshortcuts="F12" disabled={empty || scansPending} aria-describedby={pending} onClick={() => open("pay")}>
          {t("till.keys.pay")} <kbd dir="ltr" aria-hidden="true">F12</kbd>
        </button>
        <button type="button" className="btn till-btn" aria-keyshortcuts="F9" onClick={() => open("returns")}>
          {t("till.keys.returns")} <kbd dir="ltr" aria-hidden="true">F9</kbd>
        </button>
        <button type="button" className="btn till-btn" aria-keyshortcuts="F11" onClick={() => open("noSale")}>
          {t("till.keys.noSale")} <kbd dir="ltr" aria-hidden="true">F11</kbd>
        </button>
        <button type="button" className="btn till-btn" disabled={!lastSaleId} onClick={() => void reprintLast()}>
          {t("till.sell.reprint")}
        </button>
        <button type="button" className="btn till-btn" disabled={empty || scansPending} aria-describedby={pending} onClick={() => open("voidBasket")}>
          {t("till.sell.voidBasket.open")}
        </button>
      </div>

      {panel?.kind === "search" && <ProductSearchDialog onAdd={addProduct} onClose={closePanel} />}
      {panel?.kind === "quantity" && panelLine && !panelLost && (
        <QuantityDialog line={panelLine} onSubmit={(quantity) => api.setQuantity.mutateAsync({ lineId: panelLine.id, quantity })} onClose={closePanel} />
      )}
      {panel?.kind === "override" && panelLine && !panelLost && (
        <OverrideDialog
          line={panelLine}
          onSubmit={(unitPriceMinor, reason) => api.override.mutateAsync({ lineId: panelLine.id, unitPriceMinor, reason })}
          onClose={closePanel}
        />
      )}
      {panel?.kind === "voidLine" && panelLine && !panelLost && (
        <VoidLineDialog
          line={panelLine}
          onSubmit={(reason) => api.voidLine.mutateAsync({ lineId: panelLine.id, ...(reason ? { reason } : {}) })}
          onClose={closePanel}
        />
      )}
      {panel?.kind === "suspend" && <SuspendDialog onConfirm={() => api.suspend.mutateAsync()} onClose={closePanel} />}
      {panel?.kind === "resume" && <SuspendedList onResume={(id) => api.resume.mutateAsync(id)} onClose={closePanel} />}
      {panel?.kind === "voidBasket" && (
        <VoidBasketDialog onSubmit={(reason) => api.voidBasket.mutateAsync({ reason })} onClose={closePanel} />
      )}

      {panel?.kind === "pay" && panel.basket && (
        <PayScreen basket={panel.basket} onPaid={(sale) => setLastSaleId(sale.id)} onClose={closePanel} />
      )}
      {panel?.kind === "customer" && <CustomerDialog onAttach={(id) => api.attachCustomer.mutateAsync(id)} onClose={closePanel} />}
      {panel?.kind === "giftCard" && <CardLoadDialog onLoad={addLoad} onClose={closePanel} />}
      {panel?.kind === "returns" && <ReturnsScreen onClose={closePanel} />}
      {panel?.kind === "noSale" && <NoSaleDialog onClose={closePanel} />}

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
        <WeightDialog code={prompt.code} onSubmit={async (grams) => { await addProduct(prompt.productId, grams); closePrompt(); }} onClose={closePrompt} />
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
