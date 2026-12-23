/** The till's function keys. Task 14's selling screen wires the handlers; labels are translated. */
export const TILL_KEYS = [
  { key: "F1", action: "gift card", labelKey: "till.keys.giftCard" },
  { key: "F2", action: "search", labelKey: "till.keys.search" },
  { key: "F3", action: "quantity", labelKey: "till.keys.quantity" },
  { key: "F4", action: "void line", labelKey: "till.keys.voidLine" },
  { key: "F5", action: "customer", labelKey: "till.keys.customer" },
  { key: "F6", action: "price override", labelKey: "till.keys.priceOverride" },
  { key: "F7", action: "suspend", labelKey: "till.keys.suspend" },
  { key: "F8", action: "resume", labelKey: "till.keys.resume" },
  { key: "F9", action: "returns", labelKey: "till.keys.returns" },
  { key: "F10", action: "cash movement", labelKey: "till.keys.cashMovement" },
  { key: "F11", action: "no-sale", labelKey: "till.keys.noSale" },
  { key: "F12", action: "pay", labelKey: "till.keys.pay" },
  { key: "Escape", action: "cancel dialog", labelKey: "till.keys.cancelDialog" },
] as const;

export type TillKey = (typeof TILL_KEYS)[number];
