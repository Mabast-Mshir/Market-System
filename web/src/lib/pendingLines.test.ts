import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, type ApiInit } from "../api/client";

vi.mock("../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../api/client";
import { forgetPendingLines, lineQueue, retryAll, startSending, type LineQueue, type StoredLine, type LineValues } from "./pendingLines";

const MILK = { id: "p1", name: { en: "Milk" }, unit_type: "each" as const, track_expiry: true };
const values = (quantity: number, over: Partial<LineValues> = {}): LineValues => ({
  product_id: "p1", quantity, damaged_quantity: 0, lot_code: null, expiry_date: null, ...over,
});

/** The rules of purchasing/receipts.py that the queue depends on. */
const lines = new Map<string, StoredLine>();
const gone = new Set<string>();
let status: "draft" | "posted" | "cancelled" = "draft";
type Fate = "ok" | "lostBefore" | "lostAfter" | number;
let fate: (n: number) => Fate = () => "ok";
let requests: { method: string; id: string; body: Record<string, unknown> }[] = [];
let holding: Promise<void> | null = null;

function serve(method: string, id: string, body: Record<string, unknown>): StoredLine | undefined {
  const refuse = (code: string, details: unknown = null, http = 409) => new ApiError(http, code, code, details);
  if (status === "cancelled") throw refuse("receipt_cancelled");
  const line = lines.get(id);
  if (method === "DELETE") {
    if (gone.has(id)) return undefined;
    if (status === "posted") throw refuse("receipt_posted");
    if (line && line.version !== body.version) throw refuse("line_changed", { line });
    lines.delete(id);
    gone.add(id);
    return undefined;
  }
  if (gone.has(id)) throw refuse("line_deleted");
  const { version, ...sent } = body as unknown as LineValues & { version: number };
  if (line && (["product_id", "quantity", "damaged_quantity", "lot_code", "expiry_date"] as const).every((k) => line[k] === sent[k])) return line;
  if (status === "posted") throw refuse("receipt_posted");
  if (!line && version > 0) throw refuse("line_deleted");
  if (line && line.version !== version) throw refuse("line_changed", { line });
  if (sent.quantity === 666) throw refuse("quantity_invalid", null, 422);
  const made = { ...sent, id, version: version + 1 } as unknown as StoredLine;
  lines.set(id, made);
  return made;
}

let confirmed: [string, StoredLine | null][] = [];
let signedOut = 0;
let refusals = 0;
let stop = () => {};
const begin = (userId = "mona") => {
  stop = startSending({
    userId,
    onConfirmed: (_, id, line) => confirmed.push([id, line]),
    onRefused: () => (refusals += 1),
    onSignedOut: () => {
      signedOut += 1;
      stop();
    },
  });
};
const settle = () => vi.advanceTimersByTimeAsync(0);
const queue = (): LineQueue => lineQueue("mona", "r1");
const shown = () => queue().snapshot().lines.map((l) => [l.values.quantity, l.state]);
/** The page is loaded again: only sessionStorage is left. */
async function reload() {
  stop();
  const kept = { ...sessionStorage };
  forgetPendingLines();
  for (const [k, v] of Object.entries(kept)) sessionStorage.setItem(k, v as string);
}

beforeEach(() => {
  vi.useFakeTimers();
  sessionStorage.clear();
  lines.clear();
  gone.clear();
  status = "draft";
  fate = () => "ok";
  requests = [];
  confirmed = [];
  signedOut = 0;
  refusals = 0;
  holding = null;
  vi.mocked(apiFetch).mockImplementation(async (path: string, init: ApiInit = {}) => {
    const [, id, version] = /lines\/([^?]+)(?:\?version=(\d+))?$/.exec(path)!;
    const body = (init.json ?? { version: Number(version) }) as Record<string, unknown>;
    requests.push({ method: init.method!, id, body });
    const what = fate(requests.length);
    if (holding) await holding;
    if (what === "lostBefore") throw new ApiError(0, "network_error", "x");
    if (typeof what === "number") throw new ApiError(what, what === 401 ? "not_authenticated" : `http_${what}`, "x");
    const answer = serve(init.method!, id, body);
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

describe("saving lines", () => {
  it("shows a line at once, saves it, and forgets it when the server confirmed it", async () => {
    const id = queue().put(MILK, values(12));
    expect(shown()).toEqual([[12, "saving"]]);
    expect(sessionStorage.length).toBe(1);
    await settle();
    expect(lines.get(id)).toMatchObject({ quantity: 12, version: 1 });
    expect(confirmed).toEqual([[id, lines.get(id)]]);
    expect(shown()).toEqual([]);
    expect(sessionStorage.length).toBe(0);
  });

  it("sends one at a time and in order", async () => {
    let free = () => {};
    holding = new Promise((r) => (free = r));
    queue().put(MILK, values(1));
    queue().put(MILK, values(2));
    await settle();
    expect(requests.map((r) => r.body.quantity)).toEqual([1]);
    free();
    await settle();
    expect(requests.map((r) => r.body.quantity)).toEqual([1, 2]);
  });

  it("resends an unanswered line with the same id, once the line is back, and with growing pauses", async () => {
    fate = (n) => (n === 1 ? "lostAfter" : n < 4 ? "lostBefore" : "ok");
    const id = queue().put(MILK, values(12));
    await settle();
    expect(shown()).toEqual([[12, "unsaved"]]);
    await vi.advanceTimersByTimeAsync(2000);
    expect(requests).toHaveLength(2);
    await vi.advanceTimersByTimeAsync(3900);
    expect(requests).toHaveLength(2);
    await vi.advanceTimersByTimeAsync(100);
    expect(requests).toHaveLength(3);
    window.dispatchEvent(new Event("online"));
    await settle();
    expect(requests.map((r) => r.id)).toEqual([id, id, id, id]);
    expect([...lines.keys()]).toEqual([id]);
    expect(shown()).toEqual([]);
  });

  it("tries again on focus and with the button", async () => {
    fate = (n) => (n < 3 ? "lostBefore" : "ok");
    queue().put(MILK, values(12));
    await settle();
    window.dispatchEvent(new Event("focus"));
    await settle();
    expect(requests).toHaveLength(2);
    retryAll();
    await settle();
    expect(shown()).toEqual([]);
  });

  it("an edit of a waiting line replaces what waits, under the same id", async () => {
    fate = () => "lostBefore";
    const id = queue().put(MILK, values(12));
    await settle();
    expect(queue().put(MILK, values(24), { id, version: 0 })).toBe(id);
    expect(shown()).toEqual([[24, "unsaved"]]);
    fate = () => "ok";
    retryAll();
    await settle();
    expect(lines.get(id)).toMatchObject({ quantity: 24, version: 1 });
  });

  it("an edit after a lost answer goes on from the first version, and is not taken for a colleague's", async () => {
    fate = (n) => (n === 1 ? "lostAfter" : "ok");
    const id = queue().put(MILK, values(12));
    await settle();
    queue().put(MILK, values(24), { id, version: 0 });
    await settle();
    expect(lines.get(id)).toMatchObject({ quantity: 24, version: 2 });
    expect(shown()).toEqual([]);
  });

  it("an edit made while the line is being sent goes out after it", async () => {
    let free = () => {};
    holding = new Promise((r) => (free = r));
    const id = queue().put(MILK, values(12));
    await settle();
    queue().put(MILK, values(13), { id, version: 0 });
    free();
    await settle();
    expect(requests.map((r) => [r.body.version, r.body.quantity])).toEqual([[0, 12], [1, 13]]);
    expect(lines.get(id)).toMatchObject({ quantity: 13, version: 2 });
  });

  it("does not let one line the server cannot digest hold up the others", async () => {
    fate = (n) => (requests[n - 1].body.quantity === 5 ? 500 : "ok");
    queue().put(MILK, values(5));
    queue().put(MILK, values(6));
    await vi.advanceTimersByTimeAsync(60_000);
    expect(shown()).toEqual([[5, "attention"]]);
    expect([...lines.values()].map((l) => l.quantity)).toEqual([6]);
  });
});

describe("removing lines", () => {
  it("a line that was never sent just goes", async () => {
    stop(); // nothing is sent
    const id = queue().put(MILK, values(12));
    queue().remove(MILK, { id, version: 0 }, values(12));
    expect(shown()).toEqual([]);
    begin();
    await settle();
    expect(requests).toEqual([]);
  });

  it("a line whose answer was lost is removed on the server too", async () => {
    fate = (n) => (n === 1 ? "lostAfter" : "ok");
    const id = queue().put(MILK, values(12));
    await settle();
    queue().remove(MILK, { id, version: 0 }, values(12));
    await settle();
    expect(requests.map((r) => [r.method, r.body.version])).toEqual([["PUT", 0], ["DELETE", 0], ["DELETE", 1]]);
    expect(lines.size).toBe(0);
    expect(shown()).toEqual([]);
    expect(confirmed.at(-1)).toEqual([id, null]);
  });

  it("asks when a colleague changed the line that is to go", async () => {
    lines.set("l1", { ...values(9), id: "l1", version: 3 } as unknown as StoredLine);
    queue().remove(MILK, { id: "l1", version: 2 }, values(12));
    await settle();
    expect(queue().snapshot().lines[0]).toMatchObject({ state: "attention", deleted: true, problem: { code: "line_changed", stored: { quantity: 9 } } });
    queue().keepMine("l1");
    await settle();
    expect(lines.size).toBe(0);
  });
});

describe("what needs a decision", () => {
  beforeEach(() => lines.set("l1", { ...values(9), id: "l1", version: 3 } as unknown as StoredLine));

  it("a colleague's edit: mine goes over it only when I say so", async () => {
    queue().put(MILK, values(12), { id: "l1", version: 2 });
    await settle();
    expect(queue().snapshot().lines[0]).toMatchObject({ state: "attention", problem: { code: "line_changed", stored: { quantity: 9, version: 3 } } });
    await vi.advanceTimersByTimeAsync(120_000);
    retryAll();
    await settle();
    expect(requests).toHaveLength(1);
    expect(refusals).toBe(1); // the page reads the delivery again
    queue().keepMine("l1");
    await settle();
    expect(lines.get("l1")).toMatchObject({ quantity: 12, version: 4 });
  });

  it("a colleague's edit is not taken for mine because an answer of mine was lost", async () => {
    fate = () => "lostBefore"; // it never got there
    queue().put(MILK, values(12), { id: "l1", version: 3 });
    await settle();
    lines.set("l1", { ...values(20), id: "l1", version: 4 } as unknown as StoredLine);
    fate = () => "ok";
    retryAll();
    await settle();
    expect(queue().snapshot().lines[0]).toMatchObject({ state: "attention", problem: { code: "line_changed", stored: { quantity: 20 } } });
    expect(lines.get("l1")?.quantity).toBe(20);
  });

  it("or theirs stays", async () => {
    queue().put(MILK, values(12), { id: "l1", version: 2 });
    await settle();
    queue().useTheirs("l1");
    expect(shown()).toEqual([]);
    expect(confirmed.at(-1)).toEqual(["l1", lines.get("l1")]);
    expect(requests).toHaveLength(1);
  });

  it("a line that was deleted is added again as a new one", async () => {
    lines.delete("l1");
    gone.add("l1");
    queue().put(MILK, values(12), { id: "l1", version: 3 });
    await settle();
    expect(queue().snapshot().lines[0].problem?.code).toBe("line_deleted");
    const id = queue().addAgain("l1");
    expect(id).not.toBe("l1");
    await settle();
    expect(lines.get(id)).toMatchObject({ quantity: 12, version: 1 });
  });

  it("a refused line says why, and the next ones go on", async () => {
    queue().put(MILK, values(666));
    queue().put(MILK, values(7));
    await settle();
    expect(queue().snapshot().lines).toMatchObject([{ state: "attention", problem: { code: "quantity_invalid" } }]);
    const { id } = queue().snapshot().lines[0];
    queue().put(MILK, values(6), { id, version: 0 });
    await settle();
    expect(lines.get(id)?.quantity).toBe(6);
  });

  it("a line that got in before the delivery was finished is saved; one that did not is not", async () => {
    fate = (n) => (n === 1 ? "lostAfter" : "lostBefore");
    const first = queue().put(MILK, values(1));
    await settle();
    const second = queue().put(MILK, values(2));
    status = "posted";
    fate = () => "ok";
    retryAll();
    await settle();
    expect(confirmed.map(([id]) => id)).toEqual([first]);
    expect(queue().snapshot().lines).toMatchObject([{ id: second, state: "attention", problem: { code: "receipt_posted" } }]);
    queue().discard(second);
    expect(shown()).toEqual([]);
  });
});

describe("codes from memory", () => {
  const code = { code: "16001018", product_id: "p1", source: "case", quantity: 24 };
  const checks = () => queue().snapshot().checks.map((c) => c.lineId);

  it("a line that is left out takes its codes along; one the server still has does not", async () => {
    vi.mocked(apiFetch).mockImplementation(async (path: string) => {
      if (path === "/api/stock/scan") throw new ApiError(0, "network_error", "x");
      throw new ApiError(409, "line_deleted", "x");
    });
    queue().addChecks(queue().put(MILK, values(24), { id: "gone", version: 1 }), [code]);
    await settle();
    expect(queue().snapshot().lines).toMatchObject([{ problem: { code: "line_deleted" } }]);
    queue().discard("gone");
    expect(checks()).toEqual([]);

    vi.mocked(apiFetch).mockImplementation(async (path: string) => {
      if (path === "/api/stock/scan") throw new ApiError(0, "network_error", "x");
      throw new ApiError(422, "quantity_invalid", "x");
    });
    queue().addChecks(queue().put(MILK, values(24), { id: "there", version: 1 }), [code]);
    await settle();
    queue().discard("there");
    expect(checks()).toEqual(["there"]);
  });

  it("only those of lines that are pending or in the delivery stay", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(0, "network_error", "x"));
    const pending = queue().put(MILK, values(1));
    queue().addChecks(pending, [code]);
    queue().addChecks("stored", [code]);
    queue().addChecks("removed", [code]);
    queue().keepChecksOf(["stored"]);
    expect(checks()).toEqual([pending, "stored"]);
  });
});

describe("a reload and other users", () => {
  it("loses nothing on a reload, and doubles nothing", async () => {
    fate = (n) => (n === 1 ? "lostAfter" : "lostBefore");
    const first = queue().put(MILK, values(12, { expiry_date: "2027-01-05", lot_code: "L1" }));
    const second = queue().put(MILK, values(5));
    await settle();
    await reload();
    fate = () => "ok";
    begin();
    expect(shown()).toEqual([[12, "saving"], [5, "saving"]]);
    await settle();
    expect([...lines.values()]).toMatchObject([
      { id: first, quantity: 12, expiry_date: "2027-01-05", lot_code: "L1", version: 1 },
      { id: second, quantity: 5, version: 1 },
    ]);
  });

  it("still knows its own unanswered edit after a reload", async () => {
    fate = (n) => (n === 1 ? "lostAfter" : "lostBefore");
    const id = queue().put(MILK, values(12));
    await settle();
    queue().put(MILK, values(24), { id, version: 0 });
    await reload();
    fate = () => "ok";
    begin();
    await settle();
    expect(lines.get(id)).toMatchObject({ quantity: 24, version: 2 });
  });

  it("stores no cost, and says that a typed one has to be typed again", async () => {
    fate = () => "lostBefore";
    const id = queue().put(MILK, values(12, { pack_size: 12, pack_cost_minor: 98765 }));
    await settle();
    expect(requests[0].body.pack_cost_minor).toBe(98765);
    expect(JSON.stringify({ ...sessionStorage })).not.toMatch(/98765|cost_minor/);
    await reload();
    begin();
    await settle();
    expect(queue().snapshot().lines[0].costLost).toBe(true);
    expect(requests.at(-1)!.body).not.toHaveProperty("pack_cost_minor");
    fate = () => "ok";
    retryAll();
    await settle();
    expect(queue().snapshot().costLost).toEqual([id]);
    queue().costSeen(id);
    expect(queue().snapshot().costLost).toEqual([]);
  });

  it("waits through an expired session for the same user", async () => {
    fate = () => 401;
    queue().put(MILK, values(12));
    await settle();
    expect(signedOut).toBe(1);
    await vi.advanceTimersByTimeAsync(300_000);
    expect(requests).toHaveLength(1);
    forgetPendingLines("mona"); // mona signs in again
    fate = () => "ok";
    begin();
    await settle();
    expect(lines.size).toBe(1);
  });

  it("goes when another user signs in, and is never sent as them", async () => {
    fate = () => "lostBefore";
    queue().put(MILK, values(12));
    await settle();
    stop();
    forgetPendingLines("omar");
    expect(sessionStorage.length).toBe(0);
    fate = () => "ok";
    begin("omar");
    await vi.advanceTimersByTimeAsync(300_000);
    expect(requests).toHaveLength(1);
    expect(shown()).toEqual([]);
  });

  it("an answer that comes after another user signed in is not shown to them", async () => {
    let free = () => {};
    holding = new Promise((r) => (free = r));
    queue().put(MILK, values(12));
    await settle();
    stop();
    forgetPendingLines("omar");
    begin("omar");
    free();
    await settle();
    expect(confirmed).toEqual([]);
    expect(sessionStorage.length).toBe(0);
  });

  it("goes when the delivery is finished", async () => {
    fate = () => "lostBefore";
    queue().put(MILK, values(12));
    await settle();
    queue().close();
    expect(sessionStorage.length).toBe(0);
    await vi.advanceTimersByTimeAsync(300_000);
    expect(requests).toHaveLength(1);
  });

  it("works where nothing can be stored", async () => {
    const full = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("full", "QuotaExceededError");
    });
    queue().put(MILK, values(12));
    await settle();
    expect(lines.size).toBe(1);
    full.mockRestore();
  });
});

describe("the clerk's own saves", () => {
  it("an edit opened before my own save was confirmed goes on from it", async () => {
    const id = queue().put(MILK, values(12));
    await settle();
    queue().put(MILK, values(24), { id, version: 1 });
    await settle();
    // the form was opened while version 1 was the newest, or even before the line was stored
    queue().put(MILK, values(36), { id, version: 1 });
    await settle();
    expect(shown()).toEqual([]);
    expect(lines.get(id)).toMatchObject({ quantity: 36, version: 3 });
    expect(queue().versionNow({ id, version: 0 })).toBe(3);
    queue().remove(MILK, { id, version: 0 }, values(36));
    await settle();
    expect(shown()).toEqual([]);
    expect(lines.size).toBe(0);
  });

  it("but not past a colleague's edit", async () => {
    const id = queue().put(MILK, values(12));
    await settle();
    lines.set(id, { ...lines.get(id)!, quantity: 50, version: 2 });
    queue().put(MILK, values(13), { id, version: 1 });
    await settle();
    queue().keepMine(id);
    await settle();
    expect(lines.get(id)).toMatchObject({ quantity: 13, version: 3 });
    expect(queue().versionNow({ id, version: 1 })).toBe(1); // version 2 was not mine
  });
});

describe("trouble around the queue", () => {
  it("a line the server cannot get through lets the others pass, and goes on itself", async () => {
    let healed = false;
    fate = (n) => (requests[n - 1].body.quantity === 5 && !healed ? 503 : "ok");
    const slow = queue().put(MILK, values(5));
    queue().put(MILK, values(6));
    queue().put(MILK, values(7));
    await vi.advanceTimersByTimeAsync(20_000);
    expect(shown()).toEqual([[5, "unsaved"]]);
    expect([...lines.values()].map((l) => l.quantity)).toEqual([6, 7]);
    healed = true;
    await vi.advanceTimersByTimeAsync(60_000);
    expect(lines.get(slow)?.quantity).toBe(5);
    expect(requests.filter((r) => r.body.quantity === 5).length).toBeLessThan(12);
  });

  it("forgets an old copy that it can no longer renew, and says so", async () => {
    fate = () => "lostBefore";
    const id = queue().put(MILK, values(12));
    await settle();
    expect(queue().snapshot().notKept).toBe(false);
    const full = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("full", "QuotaExceededError");
    });
    queue().put(MILK, values(24), { id, version: 0 });
    expect(queue().snapshot().notKept).toBe(true);
    expect(sessionStorage.length).toBe(0);
    full.mockRestore();
    queue().put(MILK, values(25), { id, version: 0 });
    expect(queue().snapshot().notKept).toBe(false);
  });

  it("works in a browser without AbortSignal.timeout, and still gives up", async () => {
    const timeout = AbortSignal.timeout;
    Object.assign(AbortSignal, { timeout: undefined });
    const signals: AbortSignal[] = [];
    vi.mocked(apiFetch).mockImplementation((_, init) => {
      signals.push(init!.signal!);
      return new Promise((_ok, fail) => init!.signal!.addEventListener("abort", () => fail(new ApiError(0, "network_error", "x"))));
    });
    queue().put(MILK, values(12));
    await vi.advanceTimersByTimeAsync(19_000);
    expect(shown()).toEqual([[12, "saving"]]);
    await vi.advanceTimersByTimeAsync(1500);
    expect(shown()).toEqual([[12, "unsaved"]]);
    Object.assign(AbortSignal, { timeout });
  });

  it("keeps what is typed over a reload, without costs", async () => {
    queue().keepDraft({ form: { count: "3" } });
    expect(sessionStorage.length).toBe(1);
    await reload();
    begin();
    expect(queue().draft()).toEqual({ form: { count: "3" } });
    queue().keepDraft(null);
    expect(sessionStorage.length).toBe(0);
    queue().keepDraft({ form: { count: "3" } });
    stop();
    forgetPendingLines("omar");
    expect(sessionStorage.length).toBe(0);
  });
});

it("ends as the clerk left it, whatever the connection does", async () => {
  for (let seed = 1; seed <= 150; seed++) {
    let x = seed * 7919;
    const rnd = (n: number) => (x = (x * 1103515245 + 12345) % 2147483648) % n;
    lines.clear();
    gone.clear();
    requests = [];
    fate = () => (["ok", "lostBefore", "lostAfter", 503] as const)[rnd(4)];
    const wanted = new Map<string, number>();
    for (let step = 0; step < 25; step++) {
      const ids = [...wanted.keys()];
      const id = ids[rnd(Math.max(ids.length, 1))];
      const version = () => queue().snapshot().lines.find((l) => l.id === id)?.version ?? lines.get(id)!.version;
      const what = rnd(5);
      const n = 1 + rnd(500);
      if (what < 2 || !id) wanted.set(queue().put(MILK, values(n)), n);
      else if (what === 2) {
        queue().put(MILK, values(n), { id, version: version() });
        wanted.set(id, n);
      } else if (what === 3) {
        queue().remove(MILK, { id, version: version() }, values(wanted.get(id)!));
        wanted.delete(id);
      } else if (rnd(3) === 0) {
        await reload();
        begin();
      }
      await vi.advanceTimersByTimeAsync(rnd(3) * 1500);
    }
    fate = () => "ok";
    retryAll();
    await vi.advanceTimersByTimeAsync(1000);
    expect(shown(), `seed ${seed}`).toEqual([]);
    expect(new Map([...lines].map(([k, l]) => [k, l.quantity])), `seed ${seed}`).toEqual(wanted);
  }
});
