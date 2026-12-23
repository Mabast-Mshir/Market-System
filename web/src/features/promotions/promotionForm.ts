import { ApiError } from "../../api/client";
import { formatMajor, parseMoney } from "../../lib/format";
import { storeLocalInput, storeLocalToIso } from "../reports/storeTime";
import { displayName } from "../products/types";
import type { Kind, Promotion, PromotionIn } from "./types";

/** The editor's state (as typed), and how it becomes a request and back. */

export type Target = { type: "product" | "category"; id: string; label: string };

export type Draft = {
  names: Record<string, string>;
  kind: Kind;
  x: string;
  y: string;
  percent: string;
  /** "Buy X get Y" has its own percentage, 100 (free) unless changed. */
  getPercent: string;
  amount: string;
  price: string;
  minSpend: string;
  priority: string;
  stackable: boolean;
  membersOnly: boolean;
  starts: string;
  ends: string;
  targets: Target[];
};

export type FieldKey =
  | `name:${string}`
  | "x" | "y" | "percent" | "amount" | "price" | "minSpend"
  | "priority" | "stackable" | "starts" | "ends" | "targets";

export type FieldError = { field: FieldKey | null; code: string };

export function draftOf(p: Promotion | null, timezone: string, exponent: number, locale: string): Draft {
  const money = (v: number | null | undefined) => (v == null ? "" : formatMajor(v, exponent));
  const local = (iso: string | undefined) => (iso ? storeLocalInput(new Date(iso), timezone) : "");
  const bxgy = p?.kind === "buy_x_get_y";
  const bp = p?.percent_bp == null ? "" : String(p.percent_bp / 100);
  return {
    names: { ...(p?.name ?? {}) },
    kind: p?.kind ?? "percent_off",
    x: p?.x == null ? "" : String(p.x),
    y: p?.y == null ? "" : String(p.y),
    percent: bxgy ? "" : bp,
    getPercent: bxgy ? bp : "100",
    amount: money(p?.amount_minor),
    price: money(p?.price_minor),
    minSpend: money(p?.min_spend_minor),
    priority: String(p?.priority ?? 0),
    stackable: p?.stackable ?? false,
    membersOnly: p?.members_only ?? false,
    starts: local(p?.starts_at),
    ends: local(p?.ends_at),
    targets: (p?.targets ?? []).map((target) => ({
      type: target.type ?? "product",
      id: "product_id" in target ? target.product_id : target.category_id,
      label: displayName(target.name, locale),
    })),
  };
}

export const KIND_FIELDS: Record<Kind, readonly ("x" | "y" | "percent" | "amount" | "price" | "minSpend")[]> = {
  percent_off: ["percent"],
  amount_off: ["amount"],
  fixed_price: ["price"],
  x_for_price: ["x", "price"],
  buy_x_get_y: ["x", "y", "percent"],
  basket_threshold: ["minSpend", "percent", "amount"],
};

/**
 * The request body (money in integer minor units, percentages in basis points, times with the
 * store's offset), or the first value that cannot be read. An empty value is left out for the
 * server to judge. `original` keeps the exact times of an edited promotion that were not touched.
 */
export function toBody(
  d: Draft,
  timezone: string,
  exponent: number,
  original: Promotion | null,
): { body: PromotionIn } | { error: FieldError } {
  let error: FieldError | null = null;
  const read = (text: string, field: FieldKey, code: string, parse: (s: string) => number | null) => {
    if (text.trim() === "") return undefined;
    const value = parse(text.trim());
    if (value === null) error ??= { field, code };
    return value ?? undefined;
  };
  const whole = (s: string) => (/^\d{1,9}$/.test(s) ? Number(s) : null);
  const money = (s: string) => parseMoney(s, exponent);
  const basisPoints = (s: string) => parseMoney(s, 2);

  const time = (text: string, iso: string | undefined, field: "starts" | "ends") => {
    if (text === "") return null;
    if (iso && storeLocalInput(new Date(iso), timezone) === text) return iso;
    const value = storeLocalToIso(text, timezone);
    if (value === null) error ??= { field, code: "datetime_invalid" };
    return value;
  };

  const has = (f: (typeof KIND_FIELDS)[Kind][number]) => KIND_FIELDS[d.kind].includes(f);
  const values = {
    x: has("x") ? read(d.x, "x", "x_invalid", whole) : undefined,
    y: has("y") ? read(d.y, "y", "x_invalid", whole) : undefined,
    percent_bp: has("percent")
      ? read(d.kind === "buy_x_get_y" ? d.getPercent : d.percent, "percent", "percent_invalid", basisPoints)
      : undefined,
    amount_minor: has("amount") ? read(d.amount, "amount", "amount_invalid", money) : undefined,
    price_minor: has("price") ? read(d.price, "price", "amount_invalid", money) : undefined,
    min_spend_minor: has("minSpend") ? read(d.minSpend, "minSpend", "amount_invalid", money) : undefined,
  };
  const priority = read(d.priority, "priority", "priority_invalid", whole) ?? 0;
  const starts = time(d.starts, original?.starts_at, "starts");
  const ends = time(d.ends, original?.ends_at, "ends");
  if (ends === null) error ??= { field: "ends", code: "datetime_invalid" };
  if (error) return { error };

  const targets = d.kind === "basket_threshold" ? [] : d.targets;
  return {
    body: {
      name: Object.fromEntries(
        Object.entries(d.names).map(([k, v]) => [k, v.trim()] as const).filter(([, v]) => v !== ""),
      ),
      kind: d.kind,
      priority,
      stackable: d.kind === "percent_off" && d.stackable,
      members_only: d.membersOnly,
      starts_at: starts,
      ends_at: ends!,
      ...Object.fromEntries(Object.entries(values).filter(([, v]) => v !== undefined)),
      product_ids: targets.filter((x) => x.type === "product").map((x) => x.id),
      category_ids: targets.filter((x) => x.type === "category").map((x) => x.id),
    },
  };
}

/** The server's X_MAX. */
const MAX_QUANTITY = 9_999;

const API_FIELDS: Record<string, FieldKey> = {
  x: "x", y: "y", percent_bp: "percent", amount_minor: "amount", price_minor: "price",
  min_spend_minor: "minSpend", starts_at: "starts", ends_at: "ends",
};

/** The field a refused save belongs to; `field: null` means the form as a whole. */
export function fieldError(e: ApiError, body: PromotionIn, defaultLocale: string): FieldError {
  const details = (e.details ?? {}) as { field?: string; locale?: string };
  const fields = KIND_FIELDS[body.kind];
  const on = (field: FieldKey | undefined): FieldError => ({ field: field ?? null, code: e.code });
  switch (e.code) {
    case "x_invalid": {
      // One code for both quantities: it is Y's fault only when X is fine and Y is not.
      const fine = (v: number | null | undefined) => v != null && v >= 1 && v <= MAX_QUANTITY;
      return on(body.kind === "buy_x_get_y" && fine(body.x) && !fine(body.y) ? "y" : "x");
    }
    case "percent_invalid":
      return on("percent");
    case "value_conflict":
      return on("amount");
    case "value_missing":
      if (body.kind === "basket_threshold") return on(body.min_spend_minor === undefined ? "minSpend" : "amount");
      return on(fields.find((f) => f !== "x" && f !== "y"));
    case "amount_invalid": {
      // The server does not say which amount: a zero is the one, else the kind's first.
      const sent = { minSpend: body.min_spend_minor, price: body.price_minor, amount: body.amount_minor };
      const money = (["minSpend", "price", "amount"] as const).filter((f) => sent[f] !== undefined);
      return on(money.find((f) => sent[f] === 0) ?? money[0]);
    }
    case "field_not_allowed":
    case "datetime_invalid":
      return on(API_FIELDS[details.field ?? ""]);
    case "starts_in_past":
      return on("starts");
    case "period_invalid":
      return on("ends");
    case "priority_invalid":
      return on("priority");
    case "stackable_kind":
      return on("stackable");
    case "targets_required":
    case "targets_forbidden":
    case "target_unknown":
      return on("targets");
    case "missing_default_locale_name":
      return on(`name:${defaultLocale}`);
    case "name_too_long":
      return on(`name:${details.locale ?? defaultLocale}`);
    default:
      return on(undefined);
  }
}
