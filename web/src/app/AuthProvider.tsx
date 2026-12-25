import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { ApiError, apiFetch } from "../api/client";
import { setSessionExpiredHandler } from "../api/queryClient";
import { initI18n } from "../i18n";
import { isUnknownOutcome } from "../lib/outcome";
import { forgetPendingLines } from "../lib/pendingLines";
import { timeoutSignal } from "../lib/timeoutSignal";
import { forgetUnsavedWork, keepUnsavedWork } from "../lib/unsavedWork";
import { clearSessionKeys } from "./clearKeys";
import { AuthContext, type AuthValue, type Me } from "./auth";

/** Between tries to reach the server when the page is opened. */
const PAUSES_MS = [2000, 4000, 8000, 15_000];
const ME_MS = 15_000;

async function applyStoreLocale(me: Me): Promise<void> {
  await initI18n(me.store.default_locale); // also sets <html lang dir> from the resolved language
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [me, setMe] = useState<Me | null>(null);
  const [loading, setLoading] = useState(true);

  const [unreachable, setUnreachable] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const retry = useCallback(() => setAttempt((n) => n + 1), []);

  useEffect(() => {
    let live = true;
    (async () => {
      let silent = false;
      try {
        const current = await apiFetch<Me>("/api/auth/me", { signal: timeoutSignal(ME_MS) });
        await applyStoreLocale(current);
        if (!live) return;
        forgetPendingLines(current.id); // someone else may have signed in in another tab
        setMe(current);
      } catch (e) {
        // 401 means "not signed in", and leads to the login page. No answer means nothing.
        silent = isUnknownOutcome(e);
        if (!(e instanceof ApiError)) console.error(e);
      } finally {
        if (live) {
          setUnreachable(silent);
          setLoading(false);
        }
      }
    })();
    return () => {
      live = false;
    };
  }, [attempt]);
  useEffect(() => {
    if (!unreachable) return;
    const timer = setTimeout(retry, PAUSES_MS[Math.min(attempt, PAUSES_MS.length - 1)]);
    window.addEventListener("online", retry);
    window.addEventListener("focus", retry);
    return () => {
      clearTimeout(timer);
      window.removeEventListener("online", retry);
      window.removeEventListener("focus", retry);
    };
  }, [unreachable, attempt, retry]);

  // A 401 from any query or mutation after sign-in means the session ended: show the login
  // page and drop cached data. No logout call (the server already considers us signed out).
  useEffect(
    () =>
      setSessionExpiredHandler(() => {
        keepUnsavedWork();
        queryClient.clear();
        setMe(null);
      }),
    [queryClient],
  );

  const login = useCallback(
    async (username: string, password: string) => {
      const current = await apiFetch<Me>("/api/auth/login", { method: "POST", json: { username, password } });
      forgetUnsavedWork(current.id); // but not this user's own
      forgetPendingLines(current.id);
      await applyStoreLocale(current);
      setMe(current);
    },
    [],
  );

  const logout = useCallback(async () => {
    try {
      await apiFetch<void>("/api/auth/logout", { method: "POST" });
    } catch {
      // Signing out locally is what matters; a failed call must not surface as an error.
    } finally {
      // Whatever the server said, this browser no longer shows the user's data.
      queryClient.clear();
      forgetUnsavedWork();
      clearSessionKeys(); // the next user never resends this one's requests
      setMe(null);
    }
  }, [queryClient]);

  const value = useMemo<AuthValue>(
    () => ({ me, loading, unreachable: unreachable ? { retry } : null, can: (p) => me?.permissions.includes(p) ?? false, login, logout }),
    [me, loading, unreachable, retry, login, logout],
  );
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
