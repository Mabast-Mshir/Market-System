import { adjustKeys } from "../features/customers/adjustKey";
import { countKeys } from "../features/counts/countKeys";
import { goodsInKeys, supplierReturnKeys } from "../features/goods-in/keys";
import { markdownKeys } from "../features/labels/markdownKeys";
import { clearManualSales } from "../features/manual-sales/manualSaleKey";
import { priceListKeys } from "../features/price-lists/priceListKey";
import { orderKeys } from "../features/purchasing/orderKeys";
import { stockAdjustKeys } from "../features/stock/stockAdjustKey";
import { cardAdjustKeys } from "../features/stored-value/cardAdjustKey";
import { supplyImportKeys } from "../features/suppliers/supplyImportKey";
import { cashMovementKeys, noSaleKeys } from "../features/till/drawerKeys";
import { resetPaymentKey } from "../features/till/paymentKey";
import { returnKeys } from "../features/till/returnKey";
import { forgetCodes } from "../lib/knownCodes";

/**
 * Forget the idempotency keys this browser holds when a user signs out or the till switches
 * cashier (M13). A key whose outcome is still unknown is KEPT: dropping it would let the same
 * entry, typed again, go out with a new key and be recorded twice. Kept keys are safe for the
 * next person: the server replays a recorded request by its key (or refuses it as another
 * till's or another body's), and records an unrecorded one exactly once. The payment key goes
 * whatever its state: a basket can be paid only once, so a new key cannot pay it twice.
 */
export function clearSessionKeys(): void {
  forgetCodes();
  resetPaymentKey();
  returnKeys.clear({ keepUnknown: true });
  cashMovementKeys.clear({ keepUnknown: true });
  noSaleKeys.clear({ keepUnknown: true });
  clearManualSales({ keepUnknown: true });
  priceListKeys.clear({ keepUnknown: true });
  supplyImportKeys.clear({ keepUnknown: true });
  orderKeys.clear({ keepUnknown: true });
  goodsInKeys.clear({ keepUnknown: true });
  countKeys.clear({ keepUnknown: true });
  supplierReturnKeys.clear({ keepUnknown: true });
  adjustKeys.clear({ keepUnknown: true });
  cardAdjustKeys.clear({ keepUnknown: true });
  stockAdjustKeys.clear({ keepUnknown: true });
  markdownKeys.clear({ keepUnknown: true });
}
