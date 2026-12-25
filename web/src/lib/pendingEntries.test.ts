import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, type ApiInit } from "../api/client";

vi.mock("../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../api/client";
import { inAreas } from "../features/counts/entries";
import type { Entry } from "../features/counts/types";
import { allPending, entryQueue, forgetPendingLines, retryAll, startSending, type Area, type EntryValues } from "./pendingLines";

const MILK = { id: "p1", name: { en: "Milk" }, unit_type: "each" as const, track_expiry: null };
const values = (quantity: number, over: Partial<EntryValues> = {}): EntryValues => ({ product_id: "p1", area: "shelf", quantity, ...over });

/** The rules of stock/counts.py that the queue depends on. */
type Stored = EntryValues & { id: string; replaced_at: string | null };
const entries = new Map<string, Stored>();
const dropped = new Set<string>();
let status: "open" | "review" | "posted" = "open";
type Fate = "ok" | "lostBefore" | "lostAfter" | number;
let fate: (n: number) => Fate = () => "ok";
let requests: { id: string; body: EntryValues; age: number }[] = [];
const ages = () => requests.map((r) => r.age);

function serve(id: string, body: EntryValues): Stored {
  const refuse = (code: string, details: unknown = null) => new ApiError(409, code, code, details);
  const { replaces, ...sent } = body;
  const there = entries.get(id);
  if (there) return there;
  if (dropped.has(id)) throw refuse("entry_replaced");
  if (status === "posted") throw refuse("count_posted");
  if (status === "review") throw refuse("count_not_open");
  if (sent.product_id === "p9") throw refuse("in_other_count", { number: "SC-000007" });
  if (replaces) {
    const others = [...entries.values()].filter((e) => !e.replaced_at && e.product_id === sent.product_id && e.area === sent.area);
    if (others.some((e) => !replaces.includes(e.id))) throw refuse("entries_changed");
    for (const e of others) e.replaced_at = "now";
    for (const r of replaces) if (!entries.has(r)) dropped.add(r);
  }
  const made = { ...sent, id, replaced_at: null };
  entries.set(id, made);
  return made;
}

let confirmed: { id: string; there: boolean; replaces: readonly string[] }[] = [];
let refused = 0;
let stop = () => {};
const begin = (userId = "mona") => {
  stop = startSending({
    userId,
    onConfirmed: () => expect.unreachable("a delivery"),
    onRefused: () => expect.unreachable("a delivery"),
    onSignedOut: () => stop(),
    counts: { onConfirmed: (_, id, entry, replaces) => confirmed.push({ id, there: entry !== null, replaces }), onRefused: () => (refused += 1) },
  });
};
const queue = () => entryQueue("mona", "c1");
const settle = () => vi.advanceTimersByTimeAsync(0);
const shown = () => queue().snapshot().lines.map((l) => [l.values.quantity, l.state]);
const live = (area: Area) => [...entries.values()].filter((e) => !e.replaced_at && e.area === area).reduce((sum, e) => sum + e.quantity, 0);
async function reload() {
  stop();
  const kept = { ...sessionStorage };
  forgetPendingLines();
  for (const [k, v] of Object.entries(kept)) sessionStorage.setItem(k, v as string);
  begin();
}

beforeEach(() => {
  vi.useFakeTimers();
  sessionStorage.clear();
  entries.clear();
  dropped.clear();
  status = "open";
  fate = () => "ok";
  requests = [];
  confirmed = [];
  refused = 0;
  vi.mocked(apiFetch).mockReset();
  vi.mocked(apiFetch).mockImplementation(async (path: string, init: ApiInit = {}) => {
    const id = /^\/api\/stock-counts\/c1\/entries\/(.+)$/.exec(path)![1];
    expect(init.method).toBe("PUT");
    const { age_seconds: age, ...body } = init.json as EntryValues & { age_seconds: number };
    requests.push({ id, body, age });
    const what = fate(requests.length);
    await Promise.resolve();
    if (typeof what === "number") throw new ApiError(what, `http_${what}`, "x");
    if (what === "lostBefore") throw new ApiError(0, "network_error", "x");
    const answer = { ...serve(id, body) };
    if (what === "lostAfter") throw new ApiError(0, "network_error", "x");
    return answer as never;
  });
  begin();
});
afterEach(() => {
  stop();
  forgetPendingLines();
  vi.useRealTimers();
});

describe("entries of a stock count", () => {
  it("one whose answer is lost is sent again as it was, and counts once", async () => {
    fate = (n) => (n === 1 ? "lostAfter" : "ok");
    const id = queue().put(MILK, values(12));
    await settle();
    expect(shown()).toEqual([[12, "unsaved"]]);
    expect(allPending()).toEqual([{ id, state: "unsaved", page: "/stock/counts/c1", of: "count" }]);
    await vi.advanceTimersByTimeAsync(2000);
    expect(shown()).toEqual([]);
    expect(requests).toEqual([{ id, body: values(12), age: 0 }, { id, body: values(12), age: 2 }]);
    expect(live("shelf")).toBe(12);
    expect(confirmed).toEqual([{ id, there: true, replaces: [] }]);
  });

  it("survives a reload, for the same user only", async () => {
    fate = () => "lostBefore";
    const id = queue().put(MILK, values(12, { area: "stockroom" }));
    await settle();
    fate = () => "ok";
    await reload();
    await settle();
    expect(requests.at(-1)).toMatchObject({ id, body: values(12, { area: "stockroom" }) });
    expect(live("stockroom")).toBe(12);
    fate = () => "lostBefore";
    queue().put(MILK, values(3));
    await settle();
    stop();
    forgetPendingLines("omar");
    expect(sessionStorage.length).toBe(0);
  });

  it("says what replaced what; one that a recount named before it arrived is done with", async () => {
    const first = queue().put(MILK, values(5));
    await settle();
    const second = queue().put(MILK, values(9, { replaces: [first] }));
    await settle();
    expect(confirmed.at(-1)).toEqual({ id: second, there: true, replaces: [first] });
    expect(live("shelf")).toBe(9);
    fate = () => "lostBefore";
    const late = queue().put(MILK, values(4));
    await settle();
    dropped.add(late);
    fate = () => "ok";
    retryAll();
    await settle();
    expect(shown()).toEqual([]);
    expect(confirmed.at(-1)).toEqual({ id: late, there: false, replaces: [] });
    expect(refused).toBe(0);
  });

  it("a refusal waits for the clerk, holds up nobody, and means that nothing is recorded", async () => {
    fate = (n) => (n === 1 ? "lostBefore" : "ok");
    const wrong = queue().put({ ...MILK, id: "p9" }, values(5, { product_id: "p9" }));
    queue().put(MILK, values(6));
    await vi.advanceTimersByTimeAsync(3000);
    const [line] = queue().snapshot().lines;
    expect([line.id, line.state, line.problem!.code, line.maybeStored]).toEqual([wrong, "attention", "in_other_count", false]);
    expect(live("shelf")).toBe(6);
    expect(refused).toBe(1);
    queue().discard(wrong);
    expect(sessionStorage.length).toBe(0);
  });

  it("one refused because the count was being reviewed goes out once it is open again", async () => {
    status = "review";
    const id = queue().put(MILK, values(6));
    await settle();
    expect(queue().snapshot().lines[0].problem!.code).toBe("count_not_open");
    status = "open";
    queue().keepMine(id);
    await settle();
    expect(live("shelf")).toBe(6);
  });

  it("says how old it is: at once is 0, and it grows while it waits", async () => {
    fate = (n) => (n === 1 ? "lostBefore" : "ok");
    queue().put(MILK, values(12));
    await vi.advanceTimersByTimeAsync(3000);
    expect(ages()).toEqual([0, 2]);
  });

  it("goes by the page's own clock while the page lives, and by the time of day after a reload", async () => {
    fate = () => "lostBefore";
    queue().put(MILK, values(12));
    await vi.advanceTimersByTimeAsync(10 * 60_000);
    vi.setSystemTime(Date.now() - 3_600_000); // the time of day is set back
    requests = [];
    retryAll();
    await settle();
    expect(ages()).toEqual([600]);
    vi.setSystemTime(Date.now() + 3_600_000);
    await reload();
    await settle();
    expect(ages().at(-1)).toBe(600);
    // never younger than nothing
    vi.setSystemTime(Date.now() - 7_200_000);
    await reload();
    await settle();
    expect(ages().at(-1)).toBe(0);
  });

  it("counts the time that the phone slept, when the page's clock stood still", async () => {
    fate = () => "lostBefore";
    queue().put(MILK, values(12));
    await settle();
    vi.setSystemTime(Date.now() + 25 * 60_000);
    requests = [];
    retryAll();
    await settle();
    expect(ages()).toEqual([1500]);
  });

  it("one that was given a new id is as old as it was", async () => {
    fate = () => "lostBefore";
    const id = queue().put(MILK, values(12));
    await vi.advanceTimersByTimeAsync(60_000);
    fate = () => "ok";
    queue().addAgain(id);
    await settle();
    expect(ages().at(-1)).toBe(60);
  });

  it("whatever the connection does, each area ends with what the clerk meant", async () => {
    for (let seed = 1; seed <= 150; seed++) {
      let x = seed * 7919;
      const rnd = (n: number) => (x = (x * 1103515245 + 12345) % 2147483648) % n;
      entries.clear();
      dropped.clear();
      requests = [];
      fate = () => (["ok", "lostBefore", "lostAfter", 503] as const)[rnd(4)];
      const meant = { shelf: 0, stockroom: 0 };
      /** What the page has read: sometimes older than what is there. */
      let read: Stored[] = [];
      for (let step = 0; step < 25; step++) {
        const area: Area = rnd(2) ? "shelf" : "stockroom";
        const n = rnd(50);
        const what = rnd(6);
        if (what < 3) {
          queue().put(MILK, values(n, { area }));
          meant[area] += n;
        } else if (what < 5) {
          read = [...entries.values()].filter((e) => !e.replaced_at).map((e) => ({ ...e }));
          const pending = queue().snapshot().lines;
          const known = inAreas("p1", read as unknown as Entry[], pending)[area].entries;
          expect(known.reduce((sum, e) => sum + e.quantity, 0), `seed ${seed}`).toBe(meant[area]);
          const unsent = pending.filter((l) => known.some((e) => e.id === l.id) && !l.maybeStored);
          for (const l of unsent) queue().discard(l.id);
          queue().put(MILK, values(n, { area, replaces: known.filter((e) => !unsent.some((l) => l.id === e.id)).map((e) => e.id) }));
          meant[area] = n;
        } else if (rnd(3) === 0) await reload();
        await vi.advanceTimersByTimeAsync(rnd(3) * 1500);
      }
      fate = () => "ok";
      retryAll();
      await vi.advanceTimersByTimeAsync(1000);
      expect(shown(), `seed ${seed}`).toEqual([]);
      expect([live("shelf"), live("stockroom")], `seed ${seed}`).toEqual([meant.shelf, meant.stockroom]);
    }
  });
});
