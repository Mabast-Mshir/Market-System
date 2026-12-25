import { useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch } from "../../api/client";
import type { components } from "../../api/schema";
import { useAuth } from "../../app/auth";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { printOrderSheet } from "./OrderSheet";
import type { Order } from "./types";

/**
 * Gives the order out, printed or as text. That does not make it sent: printing can be cancelled,
 * and a copied text still has to be pasted somewhere. For a draft (`onMark`) the user says so in a
 * step of its own.
 */
export function SendDialog({ order, onMark, onClose }: {
  order: Order;
  onMark?: () => Promise<unknown>;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const { me, can } = useAuth();
  const costsAllowed = can("costs.view");
  const [costs, setCosts] = useState(false);
  const [done, setDone] = useState<"printed" | "copied" | "refused" | "printFailed" | null>(null);
  const box = useRef<HTMLTextAreaElement>(null);
  const outcome = useRef<HTMLParagraphElement>(null);

  // Read when the dialog opens: a browser lets a page copy only right after the click.
  const text = useQuery({
    queryKey: ["orders", "text", order.id, order.updated_at],
    queryFn: () => apiFetch<components["schemas"]["OrderTextOut"]>(`/api/purchase-orders/${order.id}/text`),
    staleTime: 0,
    gcTime: 0,
    refetchOnWindowFocus: false,
  });
  const mark = useMutation({ mutationFn: async () => onMark?.() });

  function print() {
    mark.reset();
    try {
      printOrderSheet({ order, store: me!.store, costs: costs && costsAllowed, now: new Date() });
      setDone("printed");
    } catch {
      setDone("printFailed");
    }
  }
  async function copy(message: string) {
    mark.reset();
    try {
      await navigator.clipboard.writeText(message); // undefined on a page without https
      setDone("copied");
    } catch {
      setDone("refused");
    }
  }
  useEffect(() => {
    if (done === "refused") {
      box.current?.focus();
      box.current?.select();
    } else if (done) outcome.current?.focus();
  }, [done]);

  return (
    <Dialog title={t(onMark ? "orders.send.title" : "orders.send.againTitle")} onClose={onClose}>
      <p><strong dir="ltr">{order.number}</strong> · <bdi>{order.supplier_name}</bdi></p>
      {onMark && !order.expected_date && <p className="form-note">{t("orders.send.noDate")}</p>}
      {costsAllowed && (
        <label className="check">
          <input type="checkbox" checked={costs} onChange={(e) => setCosts(e.target.checked)} />
          {t("orders.send.costs")}
        </label>
      )}
      <div className="toolbar">
        <button type="button" className="btn btn--primary" onClick={print}>{t("orders.send.print")}</button>
        <button type="button" className="btn btn--primary" disabled={!text.isSuccess} onClick={() => text.data && void copy(text.data.text)}>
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
      {onMark && done && done !== "printFailed" && (
        <div className="next-step">
          <p>{t("orders.send.markHint")}</p>
          <button type="button" className="btn btn--primary" disabled={mark.isPending} onClick={() => mark.mutate()}>{t("orders.send.mark")}</button>
        </div>
      )}
      {mark.isError && <p role="alert" className="form-error">{apiErrorText(mark.error)}</p>}
      <div className="toolbar">
        <button type="button" className="btn" onClick={onClose}>{t("app.close")}</button>
      </div>
    </Dialog>
  );
}
