import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { apiErrorText } from "../../lib/errors";
import { useFormKeys } from "../../lib/requestKeys";
import { orderKeys, sendKeyed } from "./orderKeys";
import type { Order, OrderMade } from "./types";

/** What can be done with a stored order besides editing and sending it. */
export function OrderActions({ order, dirty, onChanged }: {
  order: Order;
  /** Something typed is not saved: a copy would not have it. */
  dirty: boolean;
  onChanged: (order: Order) => void;
}) {
  const { t } = useTranslation();
  const store = useAuth().me!.store;
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const keys = useFormKeys(orderKeys);
  const [asking, setAsking] = useState<"cancel" | "close-short" | null>(null);

  const copy = useMutation({
    mutationFn: () =>
      sendKeyed(keys, JSON.stringify([store.id, "copy", order.id]), (idempotency_key) =>
        apiFetch<OrderMade>(`/api/purchase-orders/${order.id}/copy`, { method: "POST", json: { idempotency_key } })),
    onSuccess: ({ replayed_at, ...made }) => {
      void queryClient.invalidateQueries({ queryKey: ["orders", "list"] });
      void queryClient.invalidateQueries({ queryKey: ["suggestions"] });
      void navigate(`/orders/${made.id}`, { state: { made: "copied", replayedAt: replayed_at ?? null } });
    },
  });
  const move = useMutation({
    mutationFn: (action: "cancel" | "close-short") =>
      apiFetch<Order>(`/api/purchase-orders/${order.id}/${action}`, { method: "POST" }),
    onSuccess: onChanged,
    // Perhaps it is done already, by a try whose answer was lost: show the order as it is now.
    onError: () => queryClient.invalidateQueries({ queryKey: ["orders", "detail", order.id] }),
  });
  const cancellable = order.status === "draft" || (order.status === "sent" && order.lines.every((ln) => ln.quantity_received === 0));
  const error = copy.error ?? move.error;

  return (
    <>
      <div className="toolbar">
        <button type="button" className="btn" disabled={dirty || copy.isPending} onClick={() => copy.mutate()}>{t("orders.copy")}</button>
        {order.status === "partly_received" && (
          <button type="button" className="btn" disabled={move.isPending} onClick={() => setAsking("close-short")}>{t("orders.closeShort")}</button>
        )}
        {cancellable && (
          <button type="button" className="btn" disabled={move.isPending} onClick={() => setAsking("cancel")}>{t("orders.cancel")}</button>
        )}
      </div>
      {error && <p role="alert" className="form-error">{apiErrorText(error)}</p>}
      {asking && (
        <ConfirmDialog
          title={t(asking === "cancel" ? "orders.cancel" : "orders.closeShort")}
          message={t(asking === "cancel" ? (order.status === "sent" ? "orders.cancelSent" : "orders.cancelDraft") : "orders.closeShortText", { number: order.number })}
          confirm={t(asking === "cancel" ? "orders.cancel" : "orders.closeShort")}
          onConfirm={() => move.mutate(asking)}
          onClose={() => setAsking(null)}
        />
      )}
    </>
  );
}
