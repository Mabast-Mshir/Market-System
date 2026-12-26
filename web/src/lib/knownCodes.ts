import { ApiError, apiFetch } from "../api/client";
import type { components } from "../api/schema";
import { timeoutSignal } from "./timeoutSignal";

type Scan = components["schemas"]["StockScan"];

/**
 * What codes meant that were looked up earlier, for a stockroom without a connection. In memory
 * only, for the user and store that looked them up, and not for longer than a shift. It is used
 * only when the server could not be asked, and what came of it is asked again later.
 */
const known = new Map<string, { scan: Scan; at: number }>();
const KEEP_MS = 8 * 3_600_000;
const LOOK_UP_MS = 15_000;
const keyOf = (owner: string, code: string) => `${owner}\n${code}`;

/** For signing out. */
export const forgetCodes = (): void => known.clear();

/** The server did not get the question, as far as anyone can tell. */
export const notAsked = (e: unknown) => !(e instanceof ApiError) || e.status === 0 || (e.status >= 502 && e.status <= 504);

const ask = (code: string) => apiFetch<Scan>("/api/stock/scan", { method: "POST", json: { code }, signal: timeoutSignal(LOOK_UP_MS) });

/** What a code means; `memory` if only this browser says so. `owner` names the user and the store. */
export async function lookUp(owner: string, code: string): Promise<{ scan: Scan; memory: boolean }> {
  const key = keyOf(owner, code);
  try {
    const scan = await ask(code);
    known.set(key, { scan, at: Date.now() });
    return { scan, memory: false };
  } catch (e) {
    if (e instanceof ApiError && e.code === "unknown_barcode") known.delete(key);
    const found = known.get(key);
    if (!notAsked(e) || !found || Date.now() - found.at > KEEP_MS) throw e;
    return { scan: found.scan, memory: true };
  }
}

/** A code that was taken from memory, and what it meant there. */
export type Remembered = {
  code: string;
  product_id: string;
  source: string;
  quantity: number | null;
};
/** What the server says of it: null if no product has it. */
export type Meaning = { product_id: string; name: Record<string, string>; unit_type: "each" | "weight"; quantity: number | null } | null;

/** What the server says of a code replaces what is remembered of it; null: no product has it. */
function learn(code: string, scan: Scan | null): void {
  for (const key of [...known.keys()]) {
    if (!key.endsWith(`\n${code}`)) continue;
    if (scan) known.set(key, { scan, at: Date.now() });
    else known.delete(key);
  }
}

/** Asks the server about a remembered code. Resolves with null if it still means the same, else
 *  with what it means now; rejects if there is no answer. What is remembered of it follows. */
export async function recheck(was: Remembered): Promise<{ now: Meaning } | null> {
  try {
    const scan = await ask(was.code);
    learn(was.code, scan);
    const { product_id, name, unit_type, quantity, source } = scan;
    const pack = was.source === "case" || source === "case";
    return product_id === was.product_id && (!pack || quantity === was.quantity) ? null : { now: { product_id, name, unit_type, quantity } };
  } catch (e) {
    if (!(e instanceof ApiError) || e.code !== "unknown_barcode") throw e;
    learn(was.code, null);
    return { now: null };
  }
}
