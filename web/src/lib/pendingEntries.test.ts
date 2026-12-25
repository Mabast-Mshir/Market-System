import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, type ApiInit } from "../api/client";

vi.mock("../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../api/client";
import { allWaiting, inAreas, replacing, waitingOf } from "../features/counts/entries";
import type { Entry } from "../features/counts/types";
import { momentNow } from "./moment";
import { allPending, entryQueue, forgetPendingLines, retryAll, startSending, type Area, type EntryValues } from "./pendingLines";

const MILK = { id: "p1", name: { en: "Milk" }, unit_type: "each" as const, track_expiry: null };
const values = (quantity: number, over: Partial<EntryValues> = {}): EntryValues => ({ product_id: "p1", area: "shelf", quantity, ...over });

/** The rules of stock/counts.py that the queue depends on. Times are those of the fake clock. */
type Stored = Omit<EntryValues, "replaces" | "after"> & { id: string; place: number; after: string[]; replaced_at: string | null };
type Mark = { area: Area | null; place: number; entry: string | null; reason: string };
const entries = new Map<string, Stored>();
const dropped = new Map<string, string>();
let marks: Mark[] = [];
let status: "open" | "review" | "posted" = "open";
type Fate = "ok" | "lostBefore" | "lostAfter" | number;
let fate: (n: number) => Fate = () => "ok";
/** How long a request is on its way there. */
let travel = () => 0;
let requests: { id: string; body: EntryValues; age: number }[] = [];
const ages = () => requests.map((r) => r.age);
const refuse = (code: string, details: unknown = null) => new ApiError(409, code, code, details);
const notUsed = (reason: string) => refuse("entry_replaced", { reason, at: "2026-12-25T10:00:00Z", number: null });
const alive = (area?: Area | null) => [...entries.values()].filter((e) => !e.replaced_at && (!area || e.area === area));

function giveUp(ids: readonly string[], others: Stored[], reason: string) {
  if (others.some((e) => !ids.includes(e.id))) throw refuse("entries_changed");
  for (const id of ids) {
    const e = entries.get(id);
    if (e) e.replaced_at ??= "2026-12-25T10:00:00Z";
    else if (!dropped.has(id)) dropped.set(id, reason);
  }
}
function serve(id: string, body: EntryValues, age: number): Stored {
  const { replaces, after = [], ...sent } = body;
  const there = entries.get(id);
  if (there) return there;
  if (dropped.has(id)) throw notUsed(dropped.get(id)!);
  if (status === "posted") throw refuse("count_posted");
  if (status === "review") throw refuse("count_not_open");
  if (sent.product_id === "p9") throw refuse("in_other_count", { number: "SC-000007" });
  const place = Date.now() - age * 1000;
  const mark = age > 0 && marks.find((m) => (!m.area || m.area === sent.area) && m.place > place && !(m.entry && after.includes(m.entry)));
  if (mark) throw notUsed(mark.reason);
  if (replaces) {
    giveUp(replaces, alive(sent.area).filter((e) => e.place < place && !e.after.includes(id)), "replaced");
    marks.push({ area: sent.area, place, entry: id, reason: "replaced" });
  }
  const made = { ...sent, id, place, after, replaced_at: null };
  entries.set(id, made);
  return made;
}
/** As TakeOutDialog asks for it. */
function takenOut(ids: readonly string[]) {
  giveUp(ids, alive(), "taken_out");
  marks.push({ area: null, place: Date.now(), entry: null, reason: "taken_out" });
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
  for (const [k, v] of Object.entries(kept)) sessionStorage.setItem(k, (v as string).replaceAll(/"page":"[^"]+"/g, '"page":"the one before"'));
  begin();
}

beforeEach(() => {
  vi.useFakeTimers();
  sessionStorage.clear();
  entries.clear();
  dropped.clear();
  marks = [];
  travel = () => 0;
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
    await (travel() > 0 ? new Promise((r) => setTimeout(r, travel())) : Promise.resolve());
    if (typeof what === "number") throw new ApiError(what, `http_${what}`, "x");
    if (what === "lostBefore") throw new ApiError(0, "network_error", "x");
    const answer = { ...serve(id, body, age) };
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

  it("says what replaced what; one that someone made void is not used, and that is said", async () => {
    const first = queue().put(MILK, values(5));
    await settle();
    const second = queue().put(MILK, values(9, { replaces: [first] }));
    await settle();
    expect(confirmed.at(-1)).toEqual({ id: second, there: true, replaces: [first] });
    expect(live("shelf")).toBe(9);
    fate = () => "lostBefore";
    const late = queue().put(MILK, values(4));
    await settle();
    dropped.set(late, "recount");
    fate = () => "ok";
    retryAll();
    await settle();
    const [told] = queue().snapshot().lines;
    expect([told.id, told.state, told.problem!.code]).toEqual([late, "attention", "entry_replaced"]);
    expect(told.problem!.error.details).toMatchObject({ reason: "recount" });
    expect(refused).toBe(1);
  });

  it("also one that was recorded, never answered, and replaced by a colleague since", async () => {
    fate = (n) => (n === 1 ? "lostAfter" : "ok");
    const id = queue().put(MILK, values(5));
    await settle();
    entries.get(id)!.replaced_at = "2026-12-25T14:20:00Z";
    await vi.advanceTimersByTimeAsync(3000);
    const [told] = queue().snapshot().lines;
    expect(told.problem).toMatchObject({ code: "entry_replaced", error: { details: { reason: "unknown", at: "2026-12-25T14:20:00Z" } } });
    expect(confirmed.at(-1)).toEqual({ id, there: false, replaces: [] });
  });

  it("names one that was sent after all, though the page thought it was not", async () => {
    fate = (n) => (n === 1 ? "lostAfter" : "ok");
    const old = queue().put(MILK, values(5));
    await settle();
    queue().putInstead(MILK, { ...values(7), replaces: [], after: [] }, [old]);
    await vi.advanceTimersByTimeAsync(3000);
    expect(live("shelf")).toBe(7);
    expect(shown()).toEqual([]);
  });

  it("but not what the clerk replaced here", async () => {
    fate = (n) => (n <= 4 ? "lostAfter" : "ok"); // so often that others go first
    const old = queue().put(MILK, values(5));
    await vi.advanceTimersByTimeAsync(20_000);
    queue().put(MILK, values(7, { replaces: [old], after: [old] }));
    await vi.advanceTimersByTimeAsync(60_000);
    expect(shown()).toEqual([]);
    expect(live("shelf")).toBe(7);
    expect(refused).toBe(0);  });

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

  it("takes no notice of a time of day that is changed while the page is in sight", async () => {
    fate = () => "lostBefore";
    queue().put(MILK, values(12));
    await vi.advanceTimersByTimeAsync(60_000);
    vi.setSystemTime(Date.now() + 3_600_000);
    requests = [];
    retryAll();
    await settle();
    expect(ages()).toEqual([60]);
  });

  it("counts the time that the phone slept, when the page's clock stood still", async () => {
    fate = () => "lostBefore";
    queue().put(MILK, values(12));
    await settle();
    Object.defineProperty(document, "visibilityState", { value: "hidden", configurable: true });
    document.dispatchEvent(new Event("visibilitychange"));
    vi.setSystemTime(Date.now() + 25 * 60_000);
    Reflect.deleteProperty(document, "visibilityState");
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

  it("whatever the connection does, each area ends with what the clerk meant, and nothing is refused", async () => {
    for (let seed = 1; seed <= 3000; seed++) {
      let x = seed * 7919;
      const rnd = (n: number) => (x = (x * 1103515245 + 12345) % 2147483648) % n;
      entries.clear();
      dropped.clear();
      marks = [];
      requests = [];
      confirmed = [];
      refused = 0;
      let offline = false;
      fate = () => (offline ? "lostBefore" : (["ok", "ok", "lostBefore", "lostAfter", 503] as const)[rnd(5)]);
      travel = () => (offline ? 0 : rnd(3) * 1500);
      const meant = { shelf: 0, stockroom: 0 };
      /** What the page has read: without a connection nothing newer than before, and its own. */
      let read: Stored[] = [];
      let seen = 0;
      const look = () => {
        for (; seen < confirmed.length; seen++) {
          const { id, there, replaces } = confirmed[seen];
          read = read.filter((e) => e.id !== id && !replaces.includes(e.id));
          if (there) read.push({ ...entries.get(id)!, replaced_at: null });
        }
        if (!offline && rnd(2)) read = alive().map((e) => ({ ...e }));
        return read as unknown as Entry[];
      };
      const replace = (area: Area, n: number) => {
        const pending = queue().snapshot().lines;
        const known = inAreas("p1", look(), pending)[area].entries;
        expect(known.reduce((sum, e) => sum + e.quantity, 0), `seed ${seed}`).toBe(meant[area]);
        const { discard, replaces } = replacing(known, pending);
        queue().putInstead(MILK, { ...values(n, { area }), replaces, after: waitingOf("p1", area, allWaiting(pending)) }, discard);
        meant[area] = n;
      };
      for (let step = 0; step < 25; step++) {
        await vi.advanceTimersByTimeAsync(700 + rnd(3) * 1500);
        const area: Area = rnd(2) ? "shelf" : "stockroom";
        const what = rnd(12);
        if (what < 5) {
          const n = rnd(50);
          // As it was at the last scan, though it may be saved only a while later.
          const [when, after] = [momentNow(), waitingOf("p1", area, allWaiting(queue().snapshot().lines))];
          await vi.advanceTimersByTimeAsync(rnd(5) * 1500);
          queue().put(MILK, values(n, { area, after }), undefined, when);
          meant[area] += n;
        } else if (what < 8) {
          for (let times = 1 + rnd(3); times > 0; times--) {
            replace(area, rnd(50));
            await vi.advanceTimersByTimeAsync(600);
          }
        } else if (what === 8) await reload();
        else if (what === 9) offline = !offline;
        else if (what === 10 && offline) await vi.advanceTimersByTimeAsync(rnd(40) * 60_000);
        else if (what === 11 && !offline) {
          // It is asked for until there is an answer; meanwhile the queue goes on.
          for (let lost = true; lost; ) {
            const mine = queue().snapshot().lines;
            const ids = new Set([...alive().map((e) => e.id), ...mine.flatMap((l) => [l.id, ...(l.values.replaces ?? [])])]);
            lost = rnd(2) === 0;
            if (!lost || rnd(2)) takenOut([...ids]);
            if (!lost) for (const l of mine) queue().discard(l.id);
            else await vi.advanceTimersByTimeAsync(rnd(3) * 1000);
          }
          for (const [id] of entries) confirmed.push({ id, there: false, replaces: [] });
          [meant.shelf, meant.stockroom] = [0, 0];
        }
        expect(queue().snapshot().lines.filter((l) => l.problem && what !== 11), `seed ${seed}`).toEqual([]);
      }
      offline = false;
      fate = () => "ok";
      travel = () => 0;
      retryAll();
      await vi.advanceTimersByTimeAsync(20_000);
      expect(shown(), `seed ${seed}`).toEqual([]);
      expect([live("shelf"), live("stockroom")], `seed ${seed}`).toEqual([meant.shelf, meant.stockroom]);
    }
  }, 120_000);
});
