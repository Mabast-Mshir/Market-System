import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { ApiError, apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { apiErrorText } from "../../lib/errors";
import { isUnknownOutcome } from "../../lib/outcome";
import { useFormKeys } from "../../lib/requestKeys";
import { useMounted } from "../../lib/useMounted";
import { orderKeys, sendKeyed } from "./orderKeys";
import type { Order, OrderMade } from "./types";

/** What can be done with a stored order besides editing and sending it. */
export function OrderActions({ order, dirty, onChanged, onProblem }: {
  /** The newest version read: what is asked and done is about that one. */
  order: Order;
  /** Something typed is not saved: a copy would not have it. */
  dirty: boolean;
  onChanged: (order: Order) => void;
  /** Why it was not done, once the order was read again: the page may look different by then. */
  onProblem: (problem: unknown, now: Order | null) => void;
}) {
  const { t } = useTranslation();
  const store = useAuth().me!.store;
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const keys = useFormKeys(orderKeys);
  const mounted = useMounted();
  const [asking, setAsking] = useState<{ action: "cancel" | "close-short"; order: Order } | null>(null);

  const copy = useMutation({
    mutationFn: () =>
      sendKeyed(keys, JSON.stringify([store.id, "copy", order.id]), (idempotency_key) =>
        apiFetch<OrderMade>(`/api/purchase-orders/${order.id}/copy`, { method: "POST", json: { idempotency_key } })),
    onSuccess: ({ replayed_at, ...made }) => {
      void queryClient.invalidateQueries({ queryKey: ["orders", "list"] });
      void queryClient.invalidateQueries({ queryKey: ["suggestions"] });
      if (mounted.current) void navigate(`/orders/${made.id}`, { state: { made: "copied", replayedAt: replayed_at ?? null } });
    },
  });
  const move = useMutation({
    mutationFn: ({ action, order: read }: { action: "cancel" | "close-short"; order: Order }) =>
      apiFetch<Order>(`/api/purchase-orders/${read.id}/${action}`, { method: "POST", json: { expected_updated_at: read.updated_at } }),
    onSuccess: onChanged,
    // Changed by someone else, or done by a try whose answer was lost: show it as it is now.
    onError: async (e, { action, order: read }) => {
      const lost = isUnknownOutcome(e);
      if (!lost && !(e instanceof ApiError && e.status === 409)) return onProblem(e, null);
      try {
        const now = await apiFetch<Order>(`/api/purchase-orders/${order.id}`);
        if (lost && now.updated_at === read.updated_at) return onProblem(e, null); // it did not get there
        const done = action === "cancel" ? now.status === "cancelled" : now.closed_short;
        if (lost && done) onChanged(now);
        else onProblem(e, now);
      } catch {
        onProblem(e, null);
      }
    },
  });
  const cancellable = order.status === "draft" || (order.status === "sent" && order.lines.every((ln) => ln.quantity_received === 0));

  return (
    <>
      <div className="toolbar">
        <button type="button" className="btn" disabled={dirty || copy.isPending} onClick={() => copy.mutate()}>{t("orders.copy")}</button>
        {order.status === "partly_received" && (
          <button type="button" className="btn" disabled={move.isPending} onClick={() => setAsking({ action: "close-short", order })}>{t("orders.closeShort")}</button>
        )}
        {cancellable && (
          <button type="button" className="btn" disabled={move.isPending} onClick={() => setAsking({ action: "cancel", order })}>{t("orders.cancel")}</button>
        )}
      </div>
      {copy.isError && <p role="alert" className="form-error">{apiErrorText(copy.error)}</p>}
      {asking && (
        <ConfirmDialog
          title={t(asking.action === "cancel" ? "orders.cancel" : "orders.closeShort")}
          message={[
            t(asking.action === "cancel" ? (asking.order.status === "sent" ? "orders.cancelSent" : "orders.cancelDraft") : "orders.closeShortText", { number: order.number }),
            ...(dirty ? [t("orders.dropsTyped")] : []),
          ].join(" ")}
          confirm={t(asking.action === "cancel" ? "orders.cancel" : "orders.closeShort")}
          onConfirm={() => move.mutate(asking)}
          onClose={() => setAsking(null)}
        />
      )}
    </>
  );
}
