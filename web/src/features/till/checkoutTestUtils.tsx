import { ApiError } from "../../api/client";
import type { FakeBasket } from "./sellTestUtils";
import type { Call, FakeServer } from "./testUtils";

export const TENDERS = [
  { code: "cash", kind: "cash", label: { en: "Cash", ar: "نقداً" }, requires_reference: false },
  { code: "card", kind: "recorded", label: { en: "Card", ar: "بطاقة" }, requires_reference: true },
  { code: "voucher", kind: "recorded", label: { en: "Voucher", ar: "قسيمة" }, requires_reference: false },
];
export const POINTS_TENDER = { code: "points", kind: "points", label: { en: "Points", ar: "النقاط" }, requires_reference: false };

export const GIFT_TENDER = { code: "gift_card", kind: "gift_card", label: { en: "Gift card", ar: "بطاقة هدية" }, requires_reference: false };
export const CREDIT_TENDER = { code: "store_credit", kind: "store_credit", label: { en: "Store credit", ar: "رصيد المتجر" }, requires_reference: false };

export const RECEIPT = {
  kind: "sale", header: { legal_name: "Main Store", address: "1 High St", tax_id: "TX-9", footer: "Thank you" },
  receipt_code: "R0001", till_code: "T01", cashier: "Mona", local_time: "2026-12-21T09:30:00+00:00",
  lines: [
    { name: { en: "Milk" }, sku: "MILK", quantity: 2, unit_type: "each", unit_price_minor: 250, amount_minor: 500, discount_minor: 0, tax_rate_bp: 500 },
    { name: { en: "Bread" }, sku: "BRED", quantity: 1, unit_type: "each", unit_price_minor: 150, amount_minor: 150, discount_minor: 20, tax_rate_bp: 0 },
  ],
  amount_minor: 650, tax_minor: 24, total_minor: 650,
  bands: [{ rate_bp: 0, amount_minor: 150, tax_minor: 0 }, { rate_bp: 500, amount_minor: 500, tax_minor: 24 }],
  payments: [{ method: "cash", label: "Cash", amount_minor: 650, reference: null }],
  cash_tendered_minor: 1000, change_minor: 350, cash_rounding_minor: -2, cash_due_minor: 648, promotions: [], savings_minor: 0,
  currency_code: "USD", currency_exponent: 2, locale: "en", is_copy: false, is_manual: false, barcode: "R0001",
};

/** The server's side of payments, returns, receipts and no-sale for the checkout tests. */
export class FakeCheckout {
  /** Errors thrown by the next complete calls, in order. */
  completeErrors: ApiError[] = [];
  completes: Array<Record<string, unknown>> = [];
  returnBodies: Array<Record<string, unknown>> = [];
  returnErrors: ApiError[] = [];
  returnNeedsApproval = false;
  noSaleNeedsApproval = false;
  noSales: Array<Record<string, unknown>> = [];
  /** "POST /api/sales/sale1/receipt" or "... +approval": every receipt print asked for. */
  receiptCalls: string[] = [];
  /** Receipts already printed once: the server marks a further print a copy and wants approval. */
  printed = new Set<string>();
  receipt: Record<string, unknown> = RECEIPT;
  sale: Record<string, unknown> | null = null;
  remaining = 3;
  lookupError: ApiError | null = null;
  /** The server's refund limits; by default those of a sale nothing was returned from. */
  limits: { non_credit_max_minor: number | null; methods: { method: string; remaining_minor: number }[] } | null = null;
  basket: FakeBasket | null = null;

  saleOut(body: Record<string, unknown>) {
    const total = this.basket?.out().totals.total_minor ?? 0;
    const tenders = (body.tenders as Array<{ method: string; amount_minor: number; reference?: string }>) ?? [];
    const cash = tenders.filter((t) => t.method === "cash").reduce((s, t) => s + t.amount_minor, 0);
    const non = tenders.filter((t) => t.method !== "cash").reduce((s, t) => s + t.amount_minor, 0);
    return {
      id: "sale1", receipt_code: "R0001", total_minor: total, amount_minor: total, tax_minor: 0,
      cash_tendered_minor: cash, change_minor: cash > 0 ? Math.max(0, cash - (total - non)) : 0,
      cash_rounding_minor: 0, basket_id: body.basket_id, idempotency_key: body.idempotency_key, lines: [], payments: [],
    };
  }

  saleLimits() {
    const { payments, total_minor } = this.soldSale();
    const credit = payments.filter((p) => ["gift_card", "store_credit", "points"].includes(p.method));
    if (credit.length === 0) return { non_credit_max_minor: null, methods: [] };
    return {
      non_credit_max_minor: Math.max(0, total_minor - credit.reduce((n, p) => n + p.amount_minor, 0)),
      methods: credit.map((p) => ({ method: p.method, remaining_minor: p.amount_minor })),
    };
  }

  soldSale() {
    return {
      id: "sale1", receipt_code: "R0001", store_id: "s1", total_minor: 1000, amount_minor: 1000, tax_minor: 0,
      lines: [
        { id: "sl1", name: { en: "Milk" }, sku: "MILK", unit_type: "each", quantity: 4, unit_price_minor: 250, amount_minor: 1000, product_id: "p1" },
        { id: "sl2", name: { en: "Apples" }, sku: "APPL", unit_type: "weight", quantity: 1500, unit_price_minor: 400, amount_minor: 600, product_id: "p2" },
      ],
      payments: [
        { id: "pay1", method: "card", is_cash: false, amount_minor: 600, reference: "AUTH-77" },
        { id: "pay2", method: "cash", is_cash: true, amount_minor: 1000, reference: null },
      ],
    };
  }

  /** The server's rule (ruling F-2): the first print is the original, a later one is a copy
   *  that needs a supervisor (till.no_sale) unless the request carries an approval. */
  printReceipt(path: string, body: Record<string, unknown>, doc: Record<string, unknown>) {
    this.receiptCalls.push(`POST ${path}${body.approval ? " +approval" : ""}`);
    const copy = this.printed.has(path);
    if (copy && !body.approval) throw new ApiError(403, "approval_required", "x", { permission: "till.no_sale" });
    this.printed.add(path);
    return { ...doc, is_copy: copy };
  }

  attach(server: FakeServer, basket: FakeBasket) {
    this.basket = basket;
    server.hook = async (c: Call) => (await basket.handle(c)) ?? this.handle(c);
  }

  async handle(c: Call): Promise<unknown> {
    const { method, path } = c;
    const body = (c.json ?? {}) as Record<string, unknown>;
    if (method === "POST" && path === "/api/baskets/current/complete") {
      this.completes.push(body);
      const e = this.completeErrors.shift();
      if (e) throw e;
      this.sale = this.saleOut(body);
      this.basket?.finish();
      return this.sale;
    }
    if (method === "POST" && /^\/api\/sales\/[^/]+\/receipt$/.test(path)) {
      return this.printReceipt(path, body, this.receipt);
    }
    if (method === "POST" && path === "/api/sales/lookup") {
      if (this.lookupError) throw this.lookupError;
      return this.soldSale();
    }
    if (method === "GET" && /^\/api\/sales\/[^/]+\/returnable$/.test(path)) {
      const s = this.soldSale();
      return {
        lines: [
          { line: s.lines[0], returned_quantity: 4 - this.remaining, remaining_quantity: this.remaining },
          { line: s.lines[1], returned_quantity: 0, remaining_quantity: 1500 },
        ],
        refund_limits: this.limits ?? this.saleLimits(),
      };
    }
    if (method === "POST" && path === "/api/returns") {
      this.returnBodies.push(body);
      if (this.returnNeedsApproval && !body.approval) {
        throw new ApiError(403, "approval_required", "x", { permission: "refunds.issue" });
      }
      const e = this.returnErrors.shift();
      if (e) throw e;
      return { id: "ret1", receipt_code: "R0002", refund_minor: 500, method: body.method };
    }
    if (method === "POST" && /^\/api\/returns\/[^/]+\/receipt$/.test(path)) {
      return this.printReceipt(path, body, { ...this.receipt, kind: "return", receipt_code: "R0002" });
    }
    if (method === "POST" && path === "/api/till/no-sale") {
      this.noSales.push(body);
      if (this.noSaleNeedsApproval && !body.approval) {
        throw new ApiError(403, "approval_required", "x", { permission: "till.no_sale" });
      }
      return { ...this.receipt, kind: "no_sale", receipt_code: "", lines: [], bands: [], payments: [], barcode: "" };
    }
    return undefined;
  }
}
