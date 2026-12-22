import { useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch } from "../../api/client";
import { formatMoney } from "../../lib/format";
import { clearSessionKeys } from "../../app/clearKeys";
import type { Device, TillMe } from "./api";

export type TillSession = {
  device: Device;
  /** The signed-in cashier (from /api/auth/me), or null. */
  user: TillMe | null;
  /** Kept while locked so only the PIN is asked; cleared by switchUser. */
  username: string;
  /** Straight from /api/auth/me: a till session holds only the reduced set, not the role's. */
  permissions: string[];
  can: (permission: string) => boolean;
  locked: boolean;
  restoring: boolean;
  login: (username: string, pin: string) => Promise<void>;
  lock: () => void;
  /** Ends the till session on the server (errors ignored), then clears the username and user. */
  switchUser: () => Promise<void>;
  signOut: () => Promise<void>;
};

/**
 * The till's sign-in state. `permissions` come from /api/auth/me only: the till login response
 * lists the role's FULL permissions, which the till session itself is not allowed to use.
 */
export function useTillSessionState(enabled: boolean): Omit<TillSession, "device"> {
  const queryClient = useQueryClient();
  const [user, setUser] = useState<TillMe | null>(null);
  const [username, setUsername] = useState("");
  const [locked, setLocked] = useState(false);
  const [restoring, setRestoring] = useState(true);
  const userRef = useRef(user);
  userRef.current = user;

  // A reloaded page keeps its till session (cookie): pick it up instead of asking for the PIN.
  useEffect(() => {
    if (!enabled) return;
    let live = true;
    apiFetch<TillMe>("/api/auth/me")
      .then((me) => {
        if (live && me.till) {
          setUser(me);
          setUsername(me.username);
        }
      })
      .catch(() => {}) // not signed in (401) or unreachable: the login screen follows
      .finally(() => {
        if (live) setRestoring(false);
      });
    return () => {
      live = false;
    };
  }, [enabled]);

  const login = useCallback(
    async (name: string, pin: string) => {
      await apiFetch<unknown>("/api/till/login", { method: "POST", json: { username: name, pin } }); // body ignored
      const me = await apiFetch<TillMe>("/api/auth/me");
      setUser(me);
      setUsername(me.username);
      setLocked(false);
      void queryClient.invalidateQueries(); // calls that failed while locked run again
    },
    [queryClient],
  );
  const lock = useCallback(() => {
    if (userRef.current) setLocked(true);
  }, []);
  const switchUser = useCallback(async () => {
    try {
      await apiFetch<void>("/api/auth/logout", { method: "POST" });
    } catch {
      // The screen must still be cleared for the next cashier; a stale session is only a cookie.
    }
    clearSessionKeys(); // the next cashier never resends this one's requests
    setUser(null);
    setUsername("");
    setLocked(false);
    queryClient.removeQueries({ queryKey: ["till"], predicate: (q) => q.queryKey[1] !== "device" });
  }, [queryClient]);

  const permissions = user?.permissions ?? [];
  return { user, username, permissions, can: (p) => permissions.includes(p), locked, restoring, login, lock, switchUser, signOut: switchUser };
}

/** Calls `onIdle` after `minutes` without key or pointer input. */
export function useIdleLock(minutes: number | undefined, active: boolean, onIdle: () => void) {
  const idle = useRef(onIdle);
  idle.current = onIdle;
  useEffect(() => {
    if (!active || !minutes || minutes <= 0) return;
    const ms = minutes * 60_000;
    let timer = setTimeout(() => idle.current(), ms);
    const reset = () => {
      clearTimeout(timer);
      timer = setTimeout(() => idle.current(), ms);
    };
    const events = ["keydown", "pointerdown", "pointermove", "touchstart", "wheel"];
    for (const e of events) document.addEventListener(e, reset, true);
    return () => {
      clearTimeout(timer);
      for (const e of events) document.removeEventListener(e, reset, true);
    };
  }, [minutes, active]);
}

export const TillSessionContext = createContext<TillSession | null>(null);

export function useTillSession(): TillSession {
  const value = useContext(TillSessionContext);
  if (!value) throw new Error("useTillSession must be used inside <TillApp>");
  return value;
}

/** Money in this till's currency, in the language on screen. */
export function useTillMoney(): (minor: number) => string {
  const { device } = useTillSession();
  const { i18n } = useTranslation();
  return (minor) => formatMoney(minor, device.store.currency_exponent, device.store.currency_code, i18n.language);
}
