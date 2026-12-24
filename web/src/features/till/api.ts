import { useQuery } from "@tanstack/react-query";
import { apiFetch } from "../../api/client";
import type { components } from "../../api/schema";
import type { Me } from "../../app/auth";
import { settingsKey, type CheckoutSettings } from "../tills/api";

export type Device = components["schemas"]["DeviceOut"];
export type Shift = components["schemas"]["ShiftOut"];
/** GET /api/auth/me on a till session (the route returns a bare dict, so it is not in schema.ts). */
export type TillMe = Me & { till: { id: string; code: string; name: string } | null };

export const deviceKey = ["till", "device"] as const;
export const shiftKey = ["till", "shift"] as const;

/** What the cashier may see of the open shift: never the drawer's expected cash. */
export type OpenShift = Omit<Shift, "expected_minor" | "counted_minor" | "variance_minor">;

/**
 * The open shift of this till, or null. Under blind close a supervisor's till session can still
 * be sent the expected figure, so it is dropped here: it must not be cached or shown before the
 * close returns it.
 */
export function useCurrentShift(enabled: boolean) {
  return useQuery({
    queryKey: shiftKey,
    enabled,
    queryFn: async (): Promise<OpenShift | null> => {
      const shift = await apiFetch<Shift | null>("/api/shifts/current");
      if (!shift) return null;
      const { expected_minor: _e, counted_minor: _c, variance_minor: _v, ...open } = shift;
      void _e; void _c; void _v;
      return open;
    },
  });
}

/** The open shift's id, for the signature of the till's requests. Asks the server nothing. */
export function useShiftId(): string | undefined {
  return useCurrentShift(false).data?.id;
}

export function useTillSettings(enabled: boolean) {
  return useQuery({
    queryKey: settingsKey,
    enabled,
    queryFn: () => apiFetch<CheckoutSettings>("/api/settings/checkout"),
  });
}
