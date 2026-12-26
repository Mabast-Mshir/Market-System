import type { components } from "../../api/schema";

type Schemas = components["schemas"];

export type Supplier = Schemas["SupplierOut"];
export type SupplierIn = Schemas["SupplierIn"];
export type SupplierPageOut = Schemas["SupplierPage"];
/** A product as one supplier sells it. */
export type Offer = Schemas["SupplierProductOut"];
export type OfferIn = Schemas["SupplierProductIn"];
export type OfferPage = Schemas["SupplierProductPage"];
export type Supply = Schemas["SupplyOut"];
export type SupplyIn = Schemas["SupplyIn"];

/** Any of these lets a user read suppliers and a product's supply (suppliers/routes.py). */
export const SUPPLIER_READ = ["suppliers.manage", "purchase_orders.manage", "goods_in.receive", "supplier_returns.manage"] as const;
