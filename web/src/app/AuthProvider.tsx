import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { ApiError, apiFetch } from "../api/client";
import { applyDocumentDirection, initI18n } from "../i18n";
import { AuthContext, type AuthValue, type Me } from "./auth";

async function applyStoreLocale(me: Me): Promise<void> {
  await initI18n(me.store.default_locale);
  applyDocumentDirection(me.store.default_locale);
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
        if (live) setMe(current);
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

  const login = useCallback(
    async (username: string, password: string) => {
      const current = await apiFetch<Me>("/api/auth/login", { method: "POST", json: { username, password } });
      await applyStoreLocale(current);
      setMe(current);
    },
    [],
  );

  const logout = useCallback(async () => {
    try {
      await apiFetch<void>("/api/auth/logout", { method: "POST" });
    } finally {
      // Whatever the server said, this browser no longer shows the user's data.
      queryClient.clear();
      setMe(null);
    }
  }, [queryClient]);

  const value = useMemo<AuthValue>(
    () => ({ me, loading, can: (p) => me?.permissions.includes(p) ?? false, login, logout }),
    [me, loading, login, logout],
  );
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
