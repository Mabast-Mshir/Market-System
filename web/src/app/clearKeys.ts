import { dropManualSaleKey } from "../features/manual-sales/manualSaleKey";
import { clearCashMovementKey, clearNoSaleKey } from "../features/till/drawerKeys";
import { resetPaymentKey } from "../features/till/paymentKey";
import { clearReturnKey } from "../features/till/returnKey";

/**
 * Forget every idempotency key this browser holds, and the parked manual-sale body (M13). Called
 * when a user signs out or the till switches cashier, so the next person never resends someone
 * else's request. A key whose outcome was still unknown is dropped too: that request's fate is
 * then settled from the server's records (the Z report, the audit log), not by a retry.
 */
export function clearSessionKeys(): void {
  resetPaymentKey();
  clearReturnKey();
  clearCashMovementKey();
  clearNoSaleKey();
  dropManualSaleKey();
}
