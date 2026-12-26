import { describe, expect, it } from "vitest";
import { momentNow } from "../../lib/moment";
import type { PendingEntry } from "../../lib/pendingLines";
import { addScan, addToTally, allWaiting, inAreas, newForm, readCount, replacing, scanned, waitingOf } from "./entries";
import type { Entry } from "./types";

const MILK = { id: "p1", name: { en: "Milk" }, unit_type: "each" as const, track_expiry: null };
const RICE = { id: "p2", name: { en: "Rice" }, unit_type: "weight" as const, track_expiry: null };
const NOW = momentNow();
const AT = { when: NOW, after: ["w1"] };
const LATER = { when: { ...NOW, at: NOW.at + 5000 }, after: ["w2"] };
const piece = { product_id: "p1", source: "barcode", quantity: 1 };
const box = { product_id: "p1", source: "case", quantity: 24 };
const label = { product_id: "p2", source: "scale", quantity: 1250 };
const bare = { product_id: "p2", source: "plu", quantity: null };

describe("a count as it is typed and scanned", () => {
  it("reads pieces and kilograms, 0 too, and no barcode", () => {
    const read = (count: string, product: typeof MILK | typeof RICE = MILK) => readCount({ count, product });
    expect([read("12"), read("0"), read("١٢"), read("1.25", RICE)]).toEqual([12, 0, 12, 1250]);
    expect([read(""), read("1.5"), read("-1"), read("6001234567890"), read("1.2345", RICE), read("9999999")]).toEqual(["count", "whole", "whole", "barcode", "kg", 9999999]);
  });
  it("a first piece only names the product, the next ones count, and a case adds its pieces", () => {
    const first = addScan(newForm(MILK, "shelf"), piece, AT)!;
    expect([first.count, first.counted]).toEqual(["", false]);
    const second = addScan(first, piece, AT)!;
    expect(second.count).toBe("2");
    expect(addScan(second, box, AT)).toMatchObject({ count: "26", counted: true });
    expect(addScan(second, box, LATER)).toMatchObject(LATER); // as old as its last scan
    expect(addScan(first, box, AT)!.count).toBe("25"); // the piece was scanned too
    expect(addScan({ ...first, count: "x" }, piece, AT)).toBeNull();
  });
  it("adds what a label weighs; without a weight nothing", () => {
    const first = addScan(newForm(RICE, "shelf"), label, AT)!;
    expect(first.count).toBe("1.25");
    expect(addScan(first, label, AT)!.count).toBe("2.5");
    expect(addScan(first, bare, AT)).toBeNull();
    expect([scanned(bare, RICE), scanned(label, RICE), scanned(piece, MILK), scanned(box, MILK)]).toEqual([null, 1250, 1, 24]);
  });
  it("tallies every scan, and keeps each remembered code once", () => {
    const one = addToTally(null, MILK, "shelf", { ...piece, memory: "6001" }, 1, AT);
    expect(addToTally(addToTally(one, MILK, "shelf", { ...piece, memory: "6001" }, 1, AT), MILK, "shelf", box, 24, LATER)).toMatchObject({ units: 26, last: 24, ...LATER, memory: [{ code: "6001" }] });
  });
});

describe("what is counted of a product already", () => {
  const entry = (id: string, area: "shelf" | "stockroom", quantity: number, over: Partial<Entry> = {}) =>
    ({ id, product_id: "p1", area, quantity, counted_by_name: "Omar", not_found: null, ...over }) as Entry;
  const waiting = (id: string, quantity: number, over: Partial<PendingEntry> = {}, replaces?: string[]) =>
    ({ id, product: MILK, values: { product_id: "p1", area: "shelf", quantity, ...(replaces ? { replaces } : {}) }, problem: null, ...over }) as PendingEntry;

  it("adds up each area for itself, with what is on its way, once", () => {
    const stored = [entry("a", "shelf", 5), entry("b", "stockroom", 24), entry("c", "shelf", 7, { product_id: "p9" }), entry("z", "shelf", 0, { not_found: true })];
    const now = inAreas("p1", stored, [waiting("a", 5), waiting("d", 3)]);
    expect([now.shelf.units, now.stockroom.units]).toEqual([8, 24]);
    expect(now.shelf.entries.map((e) => [e.id, e.mine])).toEqual([["a", true], ["d", true]]);
  });
  it("leaves out what a waiting entry replaces, and what was refused", () => {
    const stored = [entry("a", "shelf", 5), entry("b", "shelf", 6)];
    expect(inAreas("p1", stored, [waiting("n", 9, {}, ["a", "b"])]).shelf.units).toBe(9);
    const refused = { problem: { code: "entries_changed", error: new Error() } } as unknown as Partial<PendingEntry>;
    expect(inAreas("p1", stored, [waiting("n", 9, refused, ["a", "b"])]).shelf.units).toBe(11);
  });
  it("a replacement takes over what those it replaces were to replace, also through several", () => {
    // stored: a. Never answered: b. Never sent: c (instead of a and b) and d (instead of c).
    const pending = [waiting("b", 5, { maybeStored: true }), waiting("c", 7, { maybeStored: false }, ["a", "b"]), waiting("d", 8, { maybeStored: false }, ["c"])];
    const known = inAreas("p1", [entry("a", "shelf", 4)], pending).shelf.entries;
    expect(known.map((e) => e.id)).toEqual(["d"]);
    expect(replacing(known, pending)).toEqual({ discard: ["c", "d"], replaces: ["a", "b"] });
    expect(waitingOf("p1", "shelf", allWaiting(pending))).toEqual(["b", "c", "d"]);
    expect(waitingOf("p1", "stockroom", allWaiting(pending))).toEqual([]);
  });
});
