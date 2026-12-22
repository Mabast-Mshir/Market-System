/** Scale (weighed/priced) EAN-13 labels. A pure port of api/src/supermarket/checkout/scale.py. */

export type ValueKind = "weight_g" | "price_minor";

export type ScaleLayout = { pattern: string; value_kind: ValueKind; value_scale: number };

export type ScaleResult =
  | { ok: true; item_code: string; value_kind: ValueKind; value: number }
  | { ok: false; reason: "no_match" | "check_digit" };

const VALUE_KINDS: readonly string[] = ["weight_g", "price_minor"];
const PATTERN = /^2[0-9][IVX]*C$/;

/** GS1 mod-10 check digit for a GTIN body (the code without its check digit). */
export function gtinCheckDigit(body: string): number {
  let total = 0;
  [...body].reverse().forEach((d, i) => {
    total += Number(d) * (i % 2 === 0 ? 3 : 1);
  });
  return (10 - (total % 10)) % 10;
}

function validate(layout: ScaleLayout): void {
  const { pattern } = layout;
  if (
    typeof pattern !== "string" ||
    pattern.length !== 13 ||
    !PATTERN.test(pattern) ||
    !VALUE_KINDS.includes(layout.value_kind) ||
    !Number.isInteger(layout.value_scale) ||
    layout.value_scale < 1
  ) {
    throw new Error("layout_invalid");
  }
  const body = pattern.slice(2, -1);
  for (const [letter, low, high] of [["I", 1, 6], ["V", 4, 6]] as const) {
    const runs = body.match(new RegExp(`${letter}+`, "g")) ?? [];
    if (runs.length !== 1 || runs[0].length < low || runs[0].length > high) throw new Error("layout_invalid");
  }
}

/** Validates raw layout objects; throws Error("layout_invalid") or Error("layout_overlap"). */
export function parseLayouts(raw: unknown[]): ScaleLayout[] {
  const layouts = raw.map((item) => {
    if (typeof item !== "object" || item === null || Array.isArray(item)) throw new Error("layout_invalid");
    const o = item as Record<string, unknown>;
    const layout = { pattern: o.pattern, value_kind: o.value_kind, value_scale: "value_scale" in o ? o.value_scale : 1 };
    validate(layout as ScaleLayout);
    return layout as ScaleLayout;
  });
  const prefixes = layouts.map((l) => l.pattern.slice(0, 2));
  if (new Set(prefixes).size !== prefixes.length) throw new Error("layout_overlap");
  return layouts;
}

/** Decodes a scanned scale label; no_match when no layout's prefix fits the scan. */
export function readScaleBarcode(scanned: string, layouts: readonly ScaleLayout[]): ScaleResult {
  let code = scanned.trim();
  if (!/^[0-9]+$/.test(code)) return { ok: false, reason: "no_match" };
  if (code.length === 14 && code[0] === "0") code = code.slice(1);
  if (code.length !== 13) return { ok: false, reason: "no_match" };
  const layout = layouts.find((l) => code.startsWith(l.pattern.slice(0, 2)));
  if (!layout) return { ok: false, reason: "no_match" };
  if (gtinCheckDigit(code.slice(0, -1)) !== Number(code[12])) return { ok: false, reason: "check_digit" };
  const pick = (letter: string) => [...code].filter((_, i) => layout.pattern[i] === letter).join("");
  return {
    ok: true,
    item_code: pick("I").replace(/^0+/, "") || "0",
    value_kind: layout.value_kind,
    value: Number(pick("V")) * layout.value_scale,
  };
}
