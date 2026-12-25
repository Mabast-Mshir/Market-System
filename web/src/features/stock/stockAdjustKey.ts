import type { components } from "../../api/schema";
import { requestKeys } from "../../lib/requestKeys";

export type Adjustment = Omit<components["schemas"]["AdjustmentBody"], "idempotency_key">;

/** The keys of stock adjustments, by store and content: wherever the same one is entered again
 *  after a lost answer, it goes out under the same key. */
export const stockAdjustKeys = requestKeys();

export const adjustSignature = (storeId: string, a: Adjustment): string =>
  JSON.stringify([storeId, a.product_id, a.movement_type, a.quantity_delta, a.reason, ...(a.batch_id ? [a.batch_id] : [])]);
