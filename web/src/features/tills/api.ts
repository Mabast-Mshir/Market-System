import { useQuery } from "@tanstack/react-query";
import { apiFetch } from "../../api/client";
import type { components } from "../../api/schema";

export type Till = components["schemas"]["TillOut"];
export type CheckoutSettings = components["schemas"]["CheckoutSettingsOut"];
export type CheckoutSettingsPatch = components["schemas"]["CheckoutSettingsPatch"];
export type Tender = components["schemas"]["TenderIn"];

export const tillsKey = ["tills"] as const;
export const settingsKey = ["checkout-settings"] as const;

export const useTills = () => useQuery({ queryKey: tillsKey, queryFn: () => apiFetch<Till[]>("/api/tills") });

export const useCheckoutSettings = () =>
  useQuery({ queryKey: settingsKey, queryFn: () => apiFetch<CheckoutSettings>("/api/settings/checkout") });

export const createTill = (body: { code: string; name: string }) =>
  apiFetch<Till>("/api/tills", { method: "POST", json: body });

export const patchTill = (id: string, body: { name?: string; is_active?: boolean }) =>
  apiFetch<Till>(`/api/tills/${id}`, { method: "PATCH", json: body });

/** Sets the httpOnly till-device cookie; the browser keeps no token in JS. */
export const registerDevice = (id: string) =>
  apiFetch<Till>(`/api/tills/${id}/register-device`, { method: "POST" });

export const saveCheckoutSettings = (body: CheckoutSettingsPatch) =>
  apiFetch<CheckoutSettings>("/api/settings/checkout", { method: "PUT", json: body });

export const setPin = (userId: string, pin: string) =>
  apiFetch<void>(`/api/users/${userId}/pin`, { method: "PUT", json: { pin } });
