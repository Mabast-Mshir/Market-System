import type { components } from "../../api/schema";

/** Shapes of the stock routes, from the generated API schema. */
type Schemas = components["schemas"];

export type Balance = Schemas["BalanceOut"];
export type BalancePage = Schemas["BalancePage"];
export type Movement = Schemas["MovementOut"];
export type MovementPage = Schemas["MovementPage"];
