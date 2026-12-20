import { MutationCache, QueryCache, QueryClient } from "@tanstack/react-query";
import { ApiError } from "./client";

let onSessionExpired: () => void = () => {};

/** AuthProvider registers what happens when any query or mutation gets a 401. */
export function setSessionExpiredHandler(fn: () => void): () => void {
  onSessionExpired = fn;
  return () => {
    if (onSessionExpired === fn) onSessionExpired = () => {};
  };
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
