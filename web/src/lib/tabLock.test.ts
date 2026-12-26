import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, type ApiInit } from "../api/client";
import { fakeTabs } from "../test/fakeTabs";

vi.mock("../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../api/client";
import { LineQueue, startSending, type LineValues } from "./pendingLines";

const MILK = { id: "p1", name: { en: "Milk" }, unit_type: "each" as const, track_expiry: false };
const values = (quantity: number): LineValues => ({ product_id: "p1", quantity, damaged_quantity: 0, lot_code: null, expiry_date: null });
class MemoryStorage {
  items = new Map<string, string>();
  getItem = (k: string) => this.items.get(k) ?? null;
  setItem = (k: string, v: string) => void this.items.set(k, v);
  removeItem = (k: string) => void this.items.delete(k);
}
const server = new Map<string, { version: number; quantity: number }>();
let online = true;
let stop = () => {};
let tabs: ReturnType<typeof fakeTabs>;
let uninstall = () => {};
/** The page of a tab is closed, and its lock with it if `freed`. */
const close = (n: number, t: { queue: LineQueue }, freed = true) => {
  tabs.kill(n);
  t.queue.rest();
  if (freed) tabs.freeLocks();
};
const step = (ms = 0) => vi.advanceTimersByTimeAsync(ms);
const tab = (storage = new MemoryStorage()) => {
  const queue = new LineQueue("mona", "r1", storage as unknown as Storage);
  return { queue, storage, shown: () => queue.snapshot().lines.map((l) => l.values.quantity), tab: () => queue.snapshot().tab };
};
/** What a browser does when a tab is duplicated. */
const copyOf = (from: MemoryStorage) => {
  const copy = new MemoryStorage();
  copy.items = new Map(from.items);
  return copy;
};

beforeEach(() => {
  vi.useFakeTimers();
  tabs = fakeTabs();
  uninstall = tabs.install();
  server.clear();
  online = true;
  vi.mocked(apiFetch).mockImplementation(async (path: string, init: ApiInit = {}) => {
    if (!online) throw new ApiError(0, "network_error", "x");
    const id = path.split("/").at(-1)!;
    const { version, ...sent } = init.json as LineValues & { version: number };
    const line = server.get(id);
    if (line && line.quantity === sent.quantity) return { ...sent, id, ...line } as never;
    if ((line?.version ?? 0) !== version) throw new ApiError(409, "line_changed", "x", { line: { ...sent, id, ...line } });
    server.set(id, { version: version + 1, quantity: sent.quantity });
    return { ...sent, id, version: version + 1 } as never;
  });
  stop = startSending({ userId: "mona", onConfirmed: () => {}, onRefused: () => {}, onSignedOut: () => {} });
});
afterEach(() => {
  stop();
  uninstall();
  vi.useRealTimers();
});

describe("one delivery in two tabs", () => {
  it("a duplicated tab sends nothing of its copy and says where the delivery is open", async () => {
    online = false;
    const a = tab();
    a.queue.hold();
    const id = a.queue.put(MILK, values(12));
    await step(50);
    const b = tab(copyOf(a.storage));
    b.queue.hold();
    await step(50);
    expect([a.tab(), b.tab()]).toEqual(["mine", "elsewhere"]);
    expect([a.shown(), b.shown()]).toEqual([[12], []]);
    a.queue.put(MILK, values(24), { id, version: 0 });
    online = true;
    a.queue.retry();
    b.queue.retry();
    await step(5000);
    expect(server.get(id)).toEqual({ version: 1, quantity: 24 });
    expect(b.storage.items.size).toBe(0);
  });

  it("hands everything over when the other tab goes on", async () => {
    online = false;
    const a = tab();
    a.queue.hold();
    const id = a.queue.put(MILK, values(12));
    await step(50);
    const b = tab();
    b.queue.hold();
    await step(50);
    b.queue.takeOver();
    await step(1000);
    expect([a.tab(), b.tab()]).toEqual(["elsewhere", "mine"]);
    expect([a.shown(), b.shown()]).toEqual([[], [12]]);
    online = true;
    b.queue.retry();
    await step(100);
    expect(server.get(id)).toEqual({ version: 1, quantity: 12 });
  });

  it("goes on by itself after a reload, while the old page is still closing", async () => {
    online = false;
    const a = tab();
    a.queue.hold();
    const id = a.queue.put(MILK, values(12));
    await step(50);
    close(0, a, false); // it answers nobody, and its lock goes a moment later
    const again = tab(a.storage);
    again.queue.hold();
    await step(100);
    expect(again.shown()).toEqual([12]);
    tabs.freeLocks();
    online = true;
    await step(5000);
    expect(again.tab()).toBe("mine");
    expect(server.get(id)).toEqual({ version: 1, quantity: 12 });
  });

  it("loses nothing that only the second tab had, and overwrites nothing with it", async () => {
    // Tab b was closed by the browser and restored, while a had gone on.
    online = false;
    const old = tab();
    const only = old.queue.put(MILK, values(5));
    const both = old.queue.put(MILK, values(12));
    await step(50);
    close(0, old);
    server.set(both, { version: 1, quantity: 99 });
    const a = tab();
    a.queue.hold();
    await step(1000);
    online = true;
    const b = tab(old.storage);
    b.queue.hold();
    await step(5000);
    expect(b.tab()).toBe("elsewhere");
    expect(server.get(only)?.quantity).toBe(5);
    expect(server.get(both)?.quantity).toBe(99);
    expect(a.queue.snapshot().lines).toMatchObject([{ id: both, state: "attention", values: { quantity: 12 } }]);
  });

  it("says after a while that another tab may have it, and takes it from one that does not answer", async () => {
    online = false;
    const a = tab();
    a.queue.hold();
    const lost = a.queue.put(MILK, values(12));
    const both = a.queue.put(MILK, values(30));
    await step(50);
    const b = tab(copyOf(a.storage)); // a duplicate, while the first tab hangs
    tabs.kill(0);
    b.queue.hold();
    await step(1000);
    expect(b.tab()).toBe("asking");
    await step(3000);
    expect(b.tab()).toBe("unsure");
    a.queue.put(MILK, values(31), { id: both, version: 0 }); // typed there just before it hung
    b.queue.takeOver();
    await step(100);
    expect(b.tab()).toBe("mine");
    expect(a.tab()).not.toBe("mine");
    expect(b.shown()).toEqual([12, 30]);
    online = true;
    b.queue.retry();
    await step(100);
    a.queue.retry(); // it comes back: it sends nothing any more
    await step(10_000);
    expect([server.get(lost)?.quantity, server.get(both)?.quantity]).toEqual([12, 30]);
  });

  it("does not say so when the lock comes in time", async () => {
    const a = tab();
    a.queue.hold();
    await step(50);
    close(0, a, false);
    const again = tab(a.storage);
    again.queue.hold();
    await step(900);
    tabs.freeLocks();
    await step(5000);
    expect(again.tab()).toBe("mine");
  });

  it("does not go on calling the lock its own after letting it go", async () => {
    const a = tab();
    a.queue.hold();
    await step(50);
    a.queue.letGo();
    await step(50);
    expect(a.tab()).toBe("free");
  });

  it("the next tab can go on once the first is closed", async () => {
    const a = tab();
    a.queue.hold();
    await step(50);
    const b = tab();
    b.queue.hold();
    await step(50);
    close(0, a);
    b.queue.takeOver();
    await step(2000);
    expect(b.tab()).toBe("mine");
  });
});
