import { apiFetch } from "../../api/client";
import type { components } from "../../api/schema";

export type SaleOut = components["schemas"]["SaleOut"];
export type ReceiptDoc = components["schemas"]["ReceiptDoc"];
export type ReturnOut = components["schemas"]["ReturnOut"];
export type ReturnableLine = components["schemas"]["ReturnableLineOut"];
export type CompleteBody = components["schemas"]["CompleteBody"];
export type ReturnBody = components["schemas"]["ReturnBody"];

/** Completes the till's open basket. The key makes a retry safe: the same key returns the same sale. */
export const completeSale = (body: CompleteBody) =>
  apiFetch<SaleOut>("/api/baskets/current/complete", { method: "POST", json: body });

export const fetchSaleReceipt = (saleId: string, copy: boolean) =>
  apiFetch<ReceiptDoc>(`/api/sales/${saleId}/receipt${copy ? "?copy=true" : ""}`);

export const fetchReturnReceipt = (returnId: string) => apiFetch<ReceiptDoc>(`/api/returns/${returnId}/receipt`);

export const findSaleByReceipt = (code: string) => apiFetch<SaleOut>(`/api/sales/by-receipt/${encodeURIComponent(code)}`);

export const fetchReturnable = (saleId: string) => apiFetch<ReturnableLine[]>(`/api/sales/${saleId}/returnable`);

export const createReturn = (body: ReturnBody) => apiFetch<ReturnOut>("/api/returns", { method: "POST", json: body });
