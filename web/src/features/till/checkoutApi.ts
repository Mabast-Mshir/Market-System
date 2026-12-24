import { apiFetch, withApproval, type ApprovalIn } from "../../api/client";
import type { components } from "../../api/schema";

export type SaleOut = components["schemas"]["SaleOut"];
export type ReceiptDoc = components["schemas"]["ReceiptDoc"];
export type ReturnOut = components["schemas"]["ReturnMadeOut"];
export type Returnable = components["schemas"]["ReturnableOut"];
export type RefundLimits = components["schemas"]["RefundLimitsOut"];
export type CompleteBody = components["schemas"]["CompleteBody"];
export type ReturnBody = components["schemas"]["ReturnBody"];

/** Completes the till's open basket. The key makes a retry safe: the same key returns the same sale. */
export const completeSale = (body: CompleteBody) =>
  apiFetch<SaleOut>("/api/baskets/current/complete", { method: "POST", json: body });

/**
 * Asks the server for a receipt to print. The server decides whether it is the original or a
 * COPY (ruling F-2): a second print opens the drawer again, so it needs a supervisor exactly like
 * a no-sale, and withApproval asks for one when the server says so.
 */
function printReceipt(path: string): Promise<ReceiptDoc> {
  return withApproval(
    (approval: ApprovalIn | undefined) => apiFetch<ReceiptDoc>(path, { method: "POST", json: { approval } }),
    "till.no_sale",
  );
}

export const printSaleReceipt = (saleId: string) => printReceipt(`/api/sales/${saleId}/receipt`);

export const printReturnReceipt = (returnId: string) => printReceipt(`/api/returns/${returnId}/receipt`);

/** The code goes in the body, never the URL (which is logged): a credit note may be scanned here. */
export const findSaleByReceipt = (code: string) =>
  apiFetch<SaleOut>("/api/sales/lookup", { method: "POST", json: { receipt_code: code } });

export const fetchReturnable = (saleId: string) => apiFetch<Returnable>(`/api/sales/${saleId}/returnable`);

export const createReturn = (body: ReturnBody) => apiFetch<ReturnOut>("/api/returns", { method: "POST", json: body });
