import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, ApprovalCancelled } from "../../api/client";

export const DUPLICATE_WINDOW_MS = 50;

type Options = {
  /** Sends one scan; resolves when the server has applied it. */
  send: (code: string) => Promise<unknown>;
  /** A scan was refused with an error that needs the cashier (a prompt). Resolves when the prompt closes. */
  onFailure: (code: string, error: unknown) => Promise<void>;
  /** A scan got no answer (network error or timeout): it may or may not have been applied. */
  onUnknownOutcome: (code: string) => void;
  /** The till is locked: nothing is sent until it is unlocked. */
  locked: boolean;
};

/**
 * Scans are sent one at a time, strictly in order. An error that needs the cashier pauses the
 * queue until its prompt closes; a 401 keeps the scan (it was not applied) and re-sends it after
 * unlock; an unknown outcome is never re-sent. Empty input and a repeat of the previous code
 * within 50 ms are ignored.
 */
/** No answer, or an answer that may come after the server committed the scan: never re-send these. */
export function isUnknownOutcome(e: unknown): boolean {
  if (e instanceof ApprovalCancelled) return e.unanswered;
  return e instanceof ApiError && (e.status === 0 || e.status >= 502 || e.code === "invalid_response");
}

export function useScanQueue(options: Options): { push: (raw: string) => void; waiting: number; busy: boolean } {
  const opts = useRef(options);
  opts.current = options;
  const queue = useRef<string[]>([]);
  const running = useRef(false);
  const stalled = useRef(false);
  const dead = useRef(false);
  const last = useRef<{ code: string; at: number } | null>(null);
  const [waiting, setWaiting] = useState(0);
  const [busy, setBusy] = useState(false);

  const pump = useCallback(async () => {
    if (running.current) return;
    running.current = true;
    setBusy(true);
    try {
      while (queue.current.length > 0 && !dead.current) {
        if (opts.current.locked) {
          stalled.current = true;
          break;
        }
        const code = queue.current.shift()!;
        setWaiting(queue.current.length);
        try {
          await opts.current.send(code);
        } catch (e) {
          if (dead.current) break;
          if (e instanceof ApiError && e.status === 401) {
            queue.current.unshift(code); // not applied: send it again after unlock
            setWaiting(queue.current.length);
            stalled.current = true;
            break;
          }
          if (isUnknownOutcome(e)) {
            opts.current.onUnknownOutcome(code);
            continue;
          }
          await opts.current.onFailure(code, e);
        }
      }
    } finally {
      running.current = false;
      setBusy(false);
    }
  }, []);

  const push = useCallback(
    (raw: string) => {
      const code = raw.trim();
      if (code === "") return;
      const now = Date.now();
      if (last.current && last.current.code === code && now - last.current.at < DUPLICATE_WINDOW_MS) return;
      last.current = { code, at: now };
      queue.current.push(code);
      setWaiting(queue.current.length);
      void pump();
    },
    [pump],
  );

  const { locked } = options;
  useEffect(() => {
    if (!locked && (stalled.current || queue.current.length > 0)) {
      stalled.current = false;
      void pump();
    }
  }, [locked, pump]);

  useEffect(() => {
    dead.current = false;
    return () => {
      dead.current = true;
    };
  }, []);

  return { push, waiting, busy };
}
