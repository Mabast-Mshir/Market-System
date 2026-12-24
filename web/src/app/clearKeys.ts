import { clearAdjustKeys } from "../features/customers/adjustKey";
import { dropManualSaleKey } from "../features/manual-sales/manualSaleKey";
import { clearPriceListKey } from "../features/price-lists/priceListKey";
import { clearStockAdjustKeys } from "../features/stock/stockAdjustKey";
import { clearCardAdjustKeys } from "../features/stored-value/cardAdjustKey";
import { clearCashMovementKey, clearNoSaleKey } from "../features/till/drawerKeys";
import { resetPaymentKey } from "../features/till/paymentKey";
import { clearReturnKey } from "../features/till/returnKey";

/**
 * Forget the idempotency keys this browser holds when a user signs out or the till switches
 * cashier (M13). A key whose outcome is still unknown is KEPT: dropping it would let the same
 * entry, typed again, go out with a new key and be recorded twice. Kept keys are safe for the
 * next person: the server replays a recorded request by its key (or refuses it as another
 * till's or another body's), and records an unrecorded one exactly once. The payment key goes
 * whatever its state: a basket can be paid only once, so a new key cannot pay it twice.
 */
export function clearSessionKeys(): void {
  resetPaymentKey();
  clearReturnKey({ keepUnknown: true });
  clearCashMovementKey({ keepUnknown: true });
  clearNoSaleKey({ keepUnknown: true });
  dropManualSaleKey({ keepUnknown: true });
  clearPriceListKey({ keepUnknown: true });
  clearAdjustKeys({ keepUnknown: true });
  clearCardAdjustKeys({ keepUnknown: true });
  clearStockAdjustKeys({ keepUnknown: true });
}
