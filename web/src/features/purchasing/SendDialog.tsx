import { useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch } from "../../api/client";
import type { components } from "../../api/schema";
import { useAuth } from "../../app/auth";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { orderTotal } from "./orderForm";
import { printOrderSheet } from "./OrderSheet";
import type { Order } from "./types";

type Text = components["schemas"]["OrderTextOut"];

/** For a draft. Both resolve with the draft as it is now if it is another version than the one
 *  asked about, and with null if the dialog has nothing left to do. */
export type Marking = {
  mark: (version: Order) => Promise<Order | null>;
  reread: () => Promise<Order | null>;
};

/**
 * Gives the order out, printed or as text. That does not make it sent: printing can be cancelled,
 * and a copied text still has to be pasted somewhere. For a draft (`draft`) the user says so in a
 * step of its own.
 *
 * What is given out and what is marked as sent is one version, `held`: the order as it was when the
 * dialog opened. A newer one takes its place only by saying so, and then has to be given out anew.
 */
export function SendDialog({ order, draft, onClose }: {
  order: Order;
  draft?: Marking;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const { me, can } = useAuth();
  const costsAllowed = can("costs.view");
  const [held, setHeld] = useState(order);
  const [changed, setChanged] = useState(false);
  const [asking, setAsking] = useState(false);
  const [costs, setCosts] = useState(false);
  const [done, setDone] = useState<"printed" | "copied" | "refused" | "printFailed" | null>(null);
  const box = useRef<HTMLTextAreaElement>(null);
  const outcome = useRef<HTMLParagraphElement>(null);
  const notice = useRef<HTMLParagraphElement>(null);

  // Read when the dialog opens: a browser lets a page copy only right after the click.
  const text = useQuery({
    queryKey: ["orders", "text", held.id, held.updated_at],
    queryFn: () => apiFetch<Text>(`/api/purchase-orders/${held.id}/text`),
    staleTime: 0,
    gcTime: 0,
    refetchOnWindowFocus: false,
  });
  function take(now: Order | null) {
    if (now === null) return;
    setHeld(now);
    setDone(null);
    setChanged(true);
  }
  const mark = useMutation({ mutationFn: async () => draft?.mark(held) ?? null, onSuccess: take });
  const reread = useMutation({ mutationFn: async () => draft?.reread() ?? null, onSuccess: take });
  const missing = costs && orderTotal(held.lines.map((ln) => ({ packs: ln.packs, cost: ln.pack_cost_minor }))) === null;

  function print() {
    mark.reset();
    setChanged(false);
    try {
      printOrderSheet({ order: held, store: me!.store, costs: costs && costsAllowed, now: new Date() });
      setDone("printed");
    } catch {
      setDone("printFailed");
    }
  }
  async function copy({ text: message, updated_at }: Text) {
    mark.reset();
    if (draft && updated_at !== held.updated_at) return reread.mutate(); // the text is of a newer version
    setChanged(false);
    try {
      await navigator.clipboard.writeText(message); // undefined on a page without https
      setDone("copied");
    } catch {
      setDone("refused");
    }
  }
  useEffect(() => {
    if (changed) notice.current?.focus();
  }, [changed, held]);
  useEffect(() => {
    if (done === "refused") {
      box.current?.focus();
      box.current?.select();
    } else if (done) outcome.current?.focus();
  }, [done]);

  return (
    <Dialog title={t(draft ? "orders.send.title" : "orders.send.againTitle")} onClose={onClose}>
      <p><strong dir="ltr">{held.number}</strong> · <bdi>{held.supplier_name}</bdi></p>
      {changed && <p ref={notice} tabIndex={-1} role="alert" className="form-error">{t("orders.send.changed")}</p>}
      {draft && !held.expected_date && <p className="form-note">{t("orders.send.noDate")}</p>}
      {costsAllowed && (
        <label className="check">
          <input type="checkbox" checked={costs} onChange={(e) => setCosts(e.target.checked)} />
          {t("orders.send.costs")}
        </label>
      )}
      {missing && <p role="status" className="form-note">{t("orders.send.costsUnknown")}</p>}
      <div className="toolbar">
        <button type="button" className="btn btn--primary" onClick={print}>{t("orders.send.print")}</button>
        <button type="button" className="btn btn--primary" disabled={!text.isSuccess || reread.isPending} onClick={() => text.data && void copy(text.data)}>
          {t("orders.send.copy")}
        </button>
      </div>
      {text.isError && (
        <p role="alert" className="form-error">
          {apiErrorText(text.error)}{" "}
          <button type="button" className="btn" onClick={() => void text.refetch()}>{t("orders.tryAgain")}</button>
        </p>
      )}
      {done === "refused" && (
        <Field label={t("orders.send.refused")}>
          {(p) => <textarea {...p} ref={box} readOnly dir="auto" rows={8} value={text.data?.text ?? ""} onFocus={(e) => e.target.select()} />}
        </Field>
      )}
      {done && done !== "refused" && (
        <p ref={outcome} tabIndex={-1} role={done === "printFailed" ? "alert" : "status"} className={done === "printFailed" ? "form-error" : undefined}>
          {t(`orders.send.${done}`)}
        </p>
      )}
      {draft && done && done !== "printFailed" && (
        <div className="next-step">
          <p>{t("orders.send.markHint")}</p>
          <button type="button" className="btn btn--primary" disabled={mark.isPending} onClick={() => mark.mutate()}>{t("orders.send.mark")}</button>
        </div>
      )}
      {draft && (done === null || done === "printFailed") && (
        <p><button type="button" className="btn" disabled={mark.isPending} onClick={() => setAsking(true)}>{t("orders.send.otherWay")}</button></p>
      )}
      {(mark.error ?? reread.error) && <p role="alert" className="form-error">{apiErrorText(mark.error ?? reread.error)}</p>}
      <div className="toolbar">
        <button type="button" className="btn" onClick={onClose}>{t("app.close")}</button>
      </div>
      {asking && (
        <ConfirmDialog
          title={t("orders.send.mark")}
          message={t(changed ? "orders.send.otherWayChanged" : "orders.send.otherWayText", { number: held.number, supplier: held.supplier_name })}
          confirm={t("orders.send.mark")}
          onConfirm={() => mark.mutate()}
          onClose={() => setAsking(false)}
        />
      )}
    </Dialog>
  );
}
