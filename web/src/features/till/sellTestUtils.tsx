import { ApiError } from "../../api/client";
import type { Call, FakeServer } from "./testUtils";

export type FakeProduct = { id: string; name: string; unit: "each" | "weight"; price: number; sku?: string };

/** The server's side of /api/baskets for the selling-screen tests. */
export class FakeBasket {
  lines: Array<Record<string, unknown>> = [];
  open = false;
  id = "b1";
  seq = 0;
  suspended: Array<Record<string, unknown>> = [];
  /** Forces the totals (to prove the client never sums lines). */
  forcedTotal: number | null = null;
  /** Applied promotions as the server reports them; each one's saving sits on its first line. */
  promotions: Array<{ promotion_id: string; name: Record<string, string>; kind: string; saving_minor: number; line_ids: string[] }> = [];
  products: Record<string, FakeProduct> = {
    "111": { id: "p1", name: "Milk", unit: "each", price: 250, sku: "MILK" },
    "222": { id: "p2", name: "Apples", unit: "weight", price: 400, sku: "APPL" },
    "333": { id: "p3", name: "Bread", unit: "each", price: 150, sku: "BRED" },
  };
  inflight = 0;
  maxInflight = 0;
  scanned: string[] = [];
  needApproval = new Set<string>();
  /** Resolves before a scan answers; lets a test hold a scan open. */
  scanGate: (() => Promise<void>) | null = null;
  failNext: ApiError | null = null;
  resumeError: ApiError | null = null;

  private line(p: FakeProduct, quantity: number) {
    const amount = p.unit === "weight" ? Math.round((p.price * quantity) / 1000) : p.price * quantity;
    this.open = true;
    this.lines.push({
      id: `l${++this.seq}`, position: this.seq, product_id: p.id, sku: p.sku ?? p.id, name: { en: p.name },
      unit_type: p.unit, quantity, unit_price_minor: p.price, original_price_minor: p.price,
      price_source: "catalogue", amount_minor: amount, discount_minor: 0, voided_at: null, barcode: null, applications: [],
    });
  }

  /** The sale went through: the till has no basket now. */
  finish() {
    this.lines = [];
    this.open = false;
  }

  out(status = "open") {
    const live = this.lines.filter((l) => !l.voided_at);
    const sum = live.reduce((s, l) => s + (l.amount_minor as number), 0);
    const discount = this.promotions.reduce((s, p) => s + p.saving_minor, 0);
    const total = this.forcedTotal ?? sum - discount;
    return {
      id: this.id, status,
      lines: this.lines.map((l) => ({
        ...l,
        applications: this.promotions
          .filter((p) => p.line_ids[0] === l.id)
          .map((p) => ({ promotion_id: p.promotion_id, discount_minor: p.saving_minor })),
      })),
      promotions: this.promotions, discount_minor: discount,
      totals: { amount_minor: total, tax_minor: 0, total_minor: total, goods_total_minor: total, bands: [] },
      card_loads: [], suspended_at: null, expires_at: null,
    };
  }

  attach(server: FakeServer) {
    server.hook = (c) => this.handle(c);
  }

  async handle(c: Call): Promise<unknown> {
    const { method, path } = c;
    const body = (c.json ?? {}) as Record<string, unknown>;
    if (method === "GET" && path === "/api/baskets/current") return this.open ? this.out() : null;
    if (method === "GET" && path === "/api/baskets/suspended") return this.suspended;
    if (method === "GET" && path.startsWith("/api/products?")) {
      const q = (new URLSearchParams(path.split("?")[1]).get("search") ?? "").toLowerCase();
      const items = Object.values(this.products)
        .filter((p) => p.name.toLowerCase().includes(q))
        .map((p) => ({ id: p.id, sku: p.sku, name: { en: p.name }, unit_type: p.unit, current_price_minor: p.price, barcodes: [] }));
      return { items, next_cursor: null };
    }
    if (!path.startsWith("/api/baskets/")) return undefined;
    if (this.failNext && (path.endsWith("/scan") || path.endsWith("/lines"))) {
      const e = this.failNext;
      this.failNext = null;
      throw e;
    }
    if (method === "POST" && path === "/api/baskets/current/scan") {
      this.inflight += 1;
      this.maxInflight = Math.max(this.maxInflight, this.inflight);
      try {
        await new Promise((r) => setTimeout(r, 2));
        if (this.scanGate) await this.scanGate();
        const code = String(body.code);
        this.scanned.push(code);
        const p = this.products[code];
        if (!p) throw new ApiError(404, "unknown_barcode", "x", { code });
        if (p.unit === "weight") throw new ApiError(409, "weight_required", "x", { product_id: p.id });
        this.line(p, 1);
        return this.out();
      } finally {
        this.inflight -= 1;
      }
    }
    if (method === "POST" && path === "/api/baskets/current/lines") {
      const p = Object.values(this.products).find((x) => x.id === body.product_id)!;
      this.line(p, body.quantity as number);
      return this.out();
    }
    const lineMatch = /^\/api\/baskets\/current\/lines\/([^/]+)(\/void|\/override)?$/.exec(path);
    if (lineMatch) {
      const line = this.lines.find((l) => l.id === lineMatch[1])!;
      if (method === "PATCH") {
        const q = body.quantity as number;
        if (q < (line.quantity as number)) throw new ApiError(409, "void_required", "x", { line_id: line.id });
        line.quantity = q;
        line.amount_minor = (line.unit_price_minor as number) * q;
        return this.out();
      }
      if (lineMatch[2] === "/void") {
        line.voided_at = "2026-12-21T09:00:00Z";
        return this.out();
      }
      if (lineMatch[2] === "/override") {
        if (this.needApproval.has("override") && !body.approval) {
          throw new ApiError(403, "approval_required", "x", { permission: "till.price_override" });
        }
        line.unit_price_minor = body.unit_price_minor;
        line.amount_minor = (body.unit_price_minor as number) * (line.quantity as number);
        line.override_reason = body.reason;
        return this.out();
      }
    }
    if (method === "POST" && path === "/api/baskets/current/void") {
      if (this.needApproval.has("void") && !body.approval) {
        throw new ApiError(403, "approval_required", "x", { permission: "till.void_basket" });
      }
      this.lines = [];
      this.open = false;
      return null; // 204
    }
    if (method === "POST" && path === "/api/baskets/current/suspend") {
      const out = { ...this.out("suspended"), suspended_at: "2026-12-21T09:30:00Z", expires_at: "2026-12-21T21:00:00Z" };
      this.suspended = [out];
      this.lines = [];
      this.open = false;
      return out;
    }
    if (method === "POST" && /\/resume$/.test(path)) {
      if (this.resumeError) throw this.resumeError;
      const b = this.suspended[0] as ReturnType<FakeBasket["out"]>;
      this.lines = b.lines as Array<Record<string, unknown>>;
      this.open = true;
      this.suspended = [];
      return this.out();
    }
    return undefined;
  }
}
