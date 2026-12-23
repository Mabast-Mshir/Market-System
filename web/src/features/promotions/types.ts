import type { components } from "../../api/schema";

export type Promotion = components["schemas"]["PromotionOut"];
export type PromotionPage = components["schemas"]["PromotionPage"];
export type PromotionIn = components["schemas"]["PromotionIn"];
export type Kind = PromotionIn["kind"];
export type Preview = components["schemas"]["PreviewOut"];

export const KINDS: readonly Kind[] = [
  "percent_off", "amount_off", "fixed_price", "x_for_price", "buy_x_get_y", "basket_threshold",
];
