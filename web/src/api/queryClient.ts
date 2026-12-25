import { MutationCache, QueryCache, QueryClient } from "@tanstack/react-query";
import { ApiError } from "./client";

type Registered = { fn: () => void; priority: number };
const handlers: Registered[] = [];

/**
 * Registers what happens when any query or mutation gets a 401. The highest priority wins
 * (the latest of equals): AuthProvider uses 0, the till app 10, so the till shows its lock
 * screen instead of the back-office sign-out. Returns the function that unregisters.
 */
export function setSessionExpiredHandler(fn: () => void, priority = 0): () => void {
  const entry = { fn, priority };
  handlers.push(entry);
  return () => {
    const i = handlers.indexOf(entry);
    if (i !== -1) handlers.splice(i, 1);
  };
}

/** For requests made outside these caches (pendingLines.ts) that got a 401. */
export function onSessionExpired(): void {
  let best: Registered | undefined;
  for (const h of handlers) if (!best || h.priority >= best.priority) best = h;
  best?.fn();
}

function handle(err: unknown) {
  if (err instanceof ApiError && err.status === 401) onSessionExpired();
}

/**
 * The login request is made with apiFetch directly (not through these caches), so its own
 * 401 stays a form error. Do not wrap login in useMutation.
 */
export function createQueryClient(): QueryClient {
  return new QueryClient({
    queryCache: new QueryCache({ onError: handle }),
    mutationCache: new MutationCache({ onError: handle }),
    defaultOptions: {
      queries: {
        staleTime: 30_000,
        retry: (count, err) => !(err instanceof ApiError && err.status >= 400 && err.status < 500) && count < 2,
      },
    },
  });
}
