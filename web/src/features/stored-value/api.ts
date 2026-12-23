import { apiFetch } from "../../api/client";
import type { components } from "../../api/schema";

export type Card = components["schemas"]["CardOut"];

/**
 * What a gift card or store credit code holds. The code is a secret: it travels in the POST body
 * only, so never call this through a cached query (the code would be in its key).
 */
export const lookupCard = (code: string) =>
  apiFetch<Card>("/api/stored-value/lookup", { method: "POST", json: { code } });

/** Past its date, by this device's clock. Only an early warning: the server decides. */
export const isExpired = (card: Card) => card.expires_at !== null && Date.parse(card.expires_at) <= Date.now();
