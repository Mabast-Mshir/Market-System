import { requestKeys } from "../../lib/requestKeys";

/**
 * The keys of returns (sale or no-receipt, lines, method, card code, reason), so a refund whose
 * outcome was unknown cannot be paid twice. A settled one leaves nothing here: `sig` may hold a
 * card's code.
 */
export const returnKeys = requestKeys();
