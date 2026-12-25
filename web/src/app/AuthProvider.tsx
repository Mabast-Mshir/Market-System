import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { ApiError, apiFetch } from "../api/client";
import { setSessionExpiredHandler } from "../api/queryClient";
import { initI18n } from "../i18n";
import { forgetPendingLines } from "../lib/pendingLines";
import { forgetUnsavedWork, keepUnsavedWork } from "../lib/unsavedWork";
import { clearSessionKeys } from "./clearKeys";
import { AuthContext, type AuthValue, type Me } from "./auth";

async function applyStoreLocale(me: Me): Promise<void> {
  await initI18n(me.store.default_locale); // also sets <html lang dir> from the resolved language
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [me, setMe] = useState<Me | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const current = await apiFetch<Me>("/api/auth/me");
        await applyStoreLocale(current);
        if (!live) return;
        forgetPendingLines(current.id); // someone else may have signed in in another tab
        setMe(current);
      } catch (e) {
        // 401 means "not signed in"; anything else also lands on the login page, whose
        // own submit will surface the real error.
        if (!(e instanceof ApiError)) console.error(e);
      } finally {
        if (live) setLoading(false);
      }
    })();
    return () => {
      live = false;
    };
  }, []);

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
    () => ({ me, loading, can: (p) => me?.permissions.includes(p) ?? false, login, logout }),
    [me, loading, login, logout],
  );
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
