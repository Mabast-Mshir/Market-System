import { focusManager } from "@tanstack/react-query";
import { useEffect, useRef, type RefObject } from "react";
import { BACKGROUND_POLL_HEADERS } from "../features/ops/OpsBanner";

/** True while the clock reads a query again: nobody asked for that read. */
export type Timed = RefObject<boolean>;

/** For the request of such a query: a timed read must not keep a forgotten session alive. */
export const pollHeaders = (timed: Timed) => (timed.current ? BACKGROUND_POLL_HEADERS : undefined);

/**
 * Reads a query again every `ms` while the page is in view, as `refetchInterval` would, but tells
 * such a read (`timed`) from the user's own: opening the page, and what a save reads again.
 */
export function useTimedReads(timed: Timed, refetch: (options: { cancelRefetch: false }) => Promise<unknown>, ms: number | false): void {
  const latest = useRef(refetch);
  useEffect(() => {
    latest.current = refetch;
  });
  useEffect(() => {
    if (ms === false) return;
    const timer = setInterval(() => {
      if (timed.current || !focusManager.isFocused()) return;
      timed.current = true;
      void latest.current({ cancelRefetch: false }).finally(() => {
        timed.current = false;
      });
    }, ms);
    return () => clearInterval(timer);
  }, [timed, ms]);
}
