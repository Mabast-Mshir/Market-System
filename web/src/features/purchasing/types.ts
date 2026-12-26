import type { components } from "../../api/schema";

type Schemas = components["schemas"];

export type Order = Schemas["OrderOut"];
/** The answer to a request with a key; `replayed_at` is set when it had been made before. */
export type OrderMade = Schemas["OrderMadeOut"];
export type OrderLine = Schemas["OrderLineOut"];
export type OrderPageOut = Schemas["OrderPage"];
export type OrderStatus = Order["status"];
export type OrderCreateBody = Schemas["OrderCreateBody"];
export type OrderUpdateBody = Schemas["OrderUpdateBody"];
export type OrderLineIn = Schemas["OrderLineIn"];
export type Suggestions = Schemas["SuggestionsOut"];
export type SuggestedSupplier = Schemas["SuggestedSupplierOut"];
export type Suggestion = Schemas["SuggestionOut"];
export type SuggestionPage = Schemas["SuggestionPage"];

export const STATUSES: readonly OrderStatus[] = ["draft", "sent", "partly_received", "received", "cancelled"];

/** Any of these lets a user read orders (purchasing/order_routes.py). */
export const ORDER_READ = ["purchase_orders.manage", "goods_in.receive"] as const;

/** The limits of purchasing/orders.py and stock/costing.py */
export const MAX_PACKS = 100_000;
export const MAX_PACK_SIZE = 1_000_000;
export const MAX_PACK_COST_MINOR = 10 ** 12;
