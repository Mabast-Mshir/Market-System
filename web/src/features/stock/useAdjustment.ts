import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, apiFetch } from "../../api/client";
import type { components } from "../../api/schema";
import { useAuth } from "../../app/auth";
import { isSettled, isUnknownOutcome } from "../../lib/outcome";
import { useFormKeys } from "../../lib/requestKeys";
import { timeoutSignal } from "../../lib/timeoutSignal";
import { useMounted } from "../../lib/useMounted";
import { sendKeyed } from "../purchasing/orderKeys";
import { adjustSignature, stockAdjustKeys, type Adjustment } from "./stockAdjustKey";

export type Recorded = components["schemas"]["AdjustmentOut"];
/** A connection may hang instead of failing. */
export const ADJUST_MS = 20_000;

/**
 * Sends one adjustment of the stock at a time, under its key. While one was never answered
 * (`unsure`), exactly that one is sent again, whatever the form says, until the server tells what
 * became of it: the form should be disabled meanwhile. `before` is one that was left like that.
 */
export function useAdjustment({ before = null, onRecorded, onUnsure, onSettled }: {
  before?: Adjustment | null;
  /** Only while the form is still there: an answer nobody sees counts as none (requestKeys.ts). */
  onRecorded: (made: Recorded, body: Adjustment) => void;
  /** No answer: the page may keep what was sent, to go on with it later. */
  onUnsure?: (body: Adjustment) => void;
  /** The server said what became of it: recorded, or refused. */
  onSettled?: () => void;
}) {
  const store = useAuth().me!.store;
  const keys = useFormKeys(stockAdjustKeys);
  const queryClient = useQueryClient();
  const mounted = useMounted();
  const [unsure, setUnsure] = useState<Adjustment | null>(before);
  const mutation = useMutation({
    networkMode: "always", // without a connection it fails at once, and the form can say so
    mutationFn: (body: Adjustment) =>
      sendKeyed(keys, adjustSignature(store.id, body), (idempotency_key) =>
        apiFetch<Recorded>("/api/stock/adjustments", { method: "POST", json: { ...body, idempotency_key }, signal: timeoutSignal(ADJUST_MS) })),
    onSuccess: (made, body) => {
      if (!mounted.current) return;
      setUnsure(null);
      onSettled?.();
      onRecorded(made, body);
    },
    onError: (e, body) => {
      if (!mounted.current) return;
      if (isUnknownOutcome(e)) {
        setUnsure(body);
        onUnsure?.(body);
      } else if (isSettled(e)) {
        setUnsure(null);
        onSettled?.();
      }
    },
    onSettled: () => void queryClient.invalidateQueries({ queryKey: ["stock"] }),
  });
  const { error } = mutation;
  return {
    send: (body: Adjustment) => mutation.mutate(unsure ?? body),
    unsure,
    isPending: mutation.isPending,
    error,
    /** What the named batch, or the stock without a date, still holds, if it is not enough. Null
     *  also if that is not told. */
    short: error instanceof ApiError && error.code === "batch_short" ? (error.details as { remaining: number | null }).remaining : null,
    reset: mutation.reset,
  };
}
