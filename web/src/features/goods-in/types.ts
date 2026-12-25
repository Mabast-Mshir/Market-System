import type { components } from "../../api/schema";

type Schemas = components["schemas"];

export type Receipt = Schemas["GoodsReceiptOut"];
export type ReceiptLine = Schemas["GoodsReceiptLineOut"];
export type ReceiptSummary = Schemas["GoodsReceiptSummaryOut"];
export type ReceiptPageOut = Schemas["GoodsReceiptPage"];
export type ReceiptStatus = ReceiptSummary["status"];
export type Difference = Schemas["DifferenceOut"];
export type Posted = Schemas["GoodsReceiptPostedOut"];
export type Corrected = Schemas["GoodsReceiptCorrectedOut"];
export type CorrectionBody = Omit<Schemas["ReceiptCorrectionIn"], "idempotency_key">;
export type StockScan = Schemas["StockScan"];

export const RECEIPT_STATUSES: readonly ReceiptStatus[] = ["draft", "posted", "cancelled"];
