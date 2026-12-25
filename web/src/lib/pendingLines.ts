import { ApiError, apiFetch } from "../api/client";
import type { components } from "../api/schema";

/**
 * The lines of deliveries that the server has not confirmed yet. A stockroom has poor signal, so
 * a line is shown at once and sent from here until there is an answer: also while the user is on
 * another page, and after the page was loaded again (they are kept in sessionStorage).
 *
 * Nothing is recorded twice: a line keeps the id it was given here, and every request names the
 * version it is based on. Of a request that was never answered nobody knows whether it was
 * recorded. It is remembered (`tries`), so that its result, met later as "the line was changed",
 * is known to be the clerk's own and not a colleague's.
 *
 * The requests of one delivery go out in order and one at a time. A line that the server refused
 * waits for the clerk's decision and holds up no other.
 */
export type LineProduct = { id: string; name: Record<string, string>; unit_type: "each" | "weight"; track_expiry: boolean | null };
export type StoredLine = components["schemas"]["GoodsReceiptLineOut"];
/** A whole line as it is sent. `pack_size` and `pack_cost_minor` go together, and only if typed. */
export type LineValues = {
  product_id: string;
  quantity: number;
  damaged_quantity: number;
  lot_code: string | null;
  expiry_date: string | null;
  pack_size?: number;
  pack_cost_minor?: number | null;
};
export type LineRef = { id: string; version: number };
/** Why the server did not take a line; `stored` is the line as it is there (line_changed). */
export type Problem = { code: string; error: ApiError; stored?: StoredLine };
export type LineState = "saving" | "unsaved" | "attention";

type Try = { version: number; values: LineValues; deleted: boolean };
type Line = {
  id: string;
  version: number;
  deleted: boolean; // to be removed on the server
  product: LineProduct;
  values: LineValues;
  problem: Problem | null;
  tries: Try[];
  /** A cost was typed, and the reload dropped it: costs are never stored in the browser. */
  costLost: boolean;
  /** Times in a row that the server failed on this very line. */
  broken: number;
};
export type PendingLine = Readonly<Omit<Line, "broken" | "tries">> & {
  state: LineState;
  /** Whether the server may have it, in some version. */
  maybeStored: boolean;
};
export type Snapshot = { lines: readonly PendingLine[]; stalled: boolean; costLost: readonly string[] };

export type Sender = {
  userId: string;
  /** The server has the line like this now (null: it is removed). Called before it leaves the queue. */
  onConfirmed: (receiptId: string, lineId: string, line: StoredLine | null) => void;
  /** A line was not taken: the delivery is no longer as this user last saw it. */
  onRefused: (receiptId: string) => void;
  /** The session ended. What is pending waits until the same user is back. */
  onSignedOut: () => void;
};

const PREFIX = "pending-lines:";
const PAUSES = [2, 4, 8, 15, 30, 60]; // seconds
const TIMEOUT_MS = 20_000;
/** After so many errors of the server itself in a row, a line stops holding up the others. */
const BROKEN_AFTER = 3;
const EMPTY: Snapshot = { lines: [], stalled: false, costLost: [] };

let sender: Sender | null = null;
const queues = new Map<string, LineQueue>();
const listeners = new Set<() => void>();
let all: readonly (PendingLine & { receiptId: string })[] = [];

const keyOf = (userId: string, receiptId: string) => `${PREFIX}${userId}:${receiptId}`;
const unknown = (e: ApiError) =>
  e.status === 0 || e.status >= 500 || e.code === "invalid_response" || e.status === 408 || e.status === 429;

function changed() {
  all = [...queues.values()].flatMap((q) => q.snapshot().lines.map((l) => ({ ...l, receiptId: q.receiptId })));
  for (const tell of [...listeners]) tell();
}

/** Whether the stored line says what was sent. A cost dropped by a reload cannot be compared. */
function says(line: StoredLine, sent: LineValues): boolean {
  return (
    line.product_id === sent.product_id && line.quantity === sent.quantity &&
    line.damaged_quantity === sent.damaged_quantity && line.lot_code === sent.lot_code &&
    line.expiry_date === sent.expiry_date &&
    (sent.pack_cost_minor === undefined || (line.pack_cost_minor === sent.pack_cost_minor && line.pack_size === sent.pack_size))
  );
}

function withoutCost({ pack_size: _size, pack_cost_minor: _cost, ...rest }: LineValues): LineValues {
  return rest;
}

export class LineQueue {
  private lines: Line[];
  private costLost: string[] = [];
  private sending = false;
  private closed = false;
  private stalled = false;
  private failures = 0;
  /** The connection came back during a request, which may be lost all the same. */
  private hurry = false;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private shown: Snapshot = EMPTY;

  constructor(readonly userId: string, readonly receiptId: string) {
    this.lines = this.load();
    this.show();
  }

  snapshot(): Snapshot {
    return this.shown;
  }

  /** Saves a line: a new one, or with `base` an edit of the one read or shown as that version. */
  put(product: LineProduct, values: LineValues, base?: LineRef): string {
    const id = base?.id ?? crypto.randomUUID();
    const line = this.lines.find((l) => l.id === id);
    if (line) Object.assign(line, { product, values, deleted: false, problem: null, broken: 0, costLost: false });
    else this.lines.push(this.fresh(id, base?.version ?? 0, product, values));
    this.costLost = this.costLost.filter((l) => l !== id);
    this.update();
    return id;
  }

  /** Removes a line of the delivery, or gives up one that is still pending. */
  remove(product: LineProduct, base: LineRef, values: LineValues): void {
    let line = this.lines.find((l) => l.id === base.id);
    if (line && line.version === 0 && line.tries.length === 0) {
      this.lines = this.lines.filter((l) => l !== line);
    } else {
      if (!line) this.lines.push((line = this.fresh(base.id, base.version, product, values)));
      Object.assign(line, { deleted: true, problem: null, broken: 0 });
    }
    this.update();
  }

  /** Over the version a colleague stored, or once more after another refusal. */
  keepMine(id: string): void {
    const line = this.find(id);
    if (!line) return;
    if (line.problem?.stored) line.version = line.problem.stored.version;
    line.problem = null;
    line.broken = 0;
    this.update();
  }

  /** The colleague's version stands. */
  useTheirs(id: string): void {
    const stored = this.find(id)?.problem?.stored;
    if (!stored) return;
    this.confirm(id, stored);
    this.drop(id);
  }

  /** The line was deleted: what the clerk has goes in as a new one. */
  addAgain(id: string): string {
    const line = this.find(id);
    if (!line) return id;
    const again = this.fresh(crypto.randomUUID(), 0, line.product, line.values);
    again.costLost = line.costLost;
    this.lines[this.lines.indexOf(line)] = again;
    this.update();
    return again.id;
  }

  /** Forgets what the clerk typed; what the server has stays. */
  discard(id: string): void {
    this.drop(id);
  }

  /** The user was told that this line's cost was not kept. */
  costSeen(id: string): void {
    this.costLost = this.costLost.filter((l) => l !== id);
    this.update();
  }

  /** The delivery is finished or cancelled: nothing more goes out. */
  close(): void {
    this.closed = true;
    clearTimeout(this.timer);
    this.lines = [];
    this.costLost = [];
    queues.delete(keyOf(this.userId, this.receiptId));
    this.store();
    this.show();
    changed();
  }

  /** Tries now, not after the pause. */
  retry(): void {
    this.failures = 0;
    this.hurry = this.sending;
    this.run();
  }

  rest(): void {
    clearTimeout(this.timer);
  }

  private find(id: string) {
    return this.lines.find((l) => l.id === id);
  }

  private fresh(id: string, version: number, product: LineProduct, values: LineValues): Line {
    return { id, version, deleted: false, product, values, problem: null, tries: [], costLost: false, broken: 0 };
  }

  private drop(id: string) {
    this.lines = this.lines.filter((l) => l.id !== id);
    this.update();
  }

  private update() {
    this.store();
    this.show();
    changed();
    this.run();
  }

  private active(): boolean {
    return !this.closed && sender?.userId === this.userId;
  }

  private confirm(id: string, line: StoredLine | null) {
    if (this.active()) sender!.onConfirmed(this.receiptId, id, line);
  }

  private run(): void {
    clearTimeout(this.timer);
    if (this.sending || !this.active()) return;
    const line = this.lines.find((l) => !l.problem);
    if (!line) return;
    void this.send(line);
  }

  private async send(line: Line): Promise<void> {
    const attempt: Try = { version: line.version, values: line.values, deleted: line.deleted };
    line.tries.push(attempt); // stored before it leaves: the page may close before the answer
    this.sending = true;
    this.store();
    this.show();
    const path = `/api/goods-in/${this.receiptId}/lines/${line.id}`;
    const signal = AbortSignal.timeout(TIMEOUT_MS); // a weak signal can leave a request hanging
    let answer: StoredLine | undefined;
    let error: ApiError | null = null;
    try {
      answer = attempt.deleted
        ? await apiFetch<undefined>(`${path}?version=${attempt.version}`, { method: "DELETE", signal })
        : await apiFetch<StoredLine>(path, { method: "PUT", json: { version: attempt.version, ...attempt.values }, signal });
    } catch (e) {
      error = e instanceof ApiError ? e : new ApiError(0, "network_error", String(e));
    }
    this.sending = false;
    if (this.closed) return;
    const hurry = this.hurry;
    this.hurry = false;
    if (error) this.failed(line, attempt, error, hurry);
    else this.saved(line, attempt, answer ?? null);
  }

  private saved(line: Line, attempt: Try, answer: StoredLine | null): void {
    this.stalled = false;
    this.failures = 0;
    this.confirm(line.id, answer);
    if (line.values === attempt.values && line.deleted === attempt.deleted) {
      if (line.costLost && !line.deleted) this.costLost.push(line.id);
      this.lines = this.lines.filter((l) => l !== line);
    } else if (answer) {
      line.version = answer.version; // edited meanwhile: that goes out next
      line.tries = [];
    }
    this.update();
  }

  private failed(line: Line, attempt: Try, error: ApiError, hurry: boolean): void {
    if (unknown(error)) {
      line.broken = error.status === 500 ? line.broken + 1 : 0;
      if (line.broken >= BROKEN_AFTER) {
        line.problem = { code: "server_failed", error };
        return this.update();
      }
      this.stalled = true;
      const pause = hurry ? 0 : PAUSES[Math.min(this.failures, PAUSES.length - 1)];
      this.failures += 1;
      this.store();
      this.show();
      changed();
      if (this.active()) this.timer = setTimeout(() => this.run(), pause * 1000);
      return;
    }
    line.tries = line.tries.filter((t) => t !== attempt); // answered: this one was not recorded
    if (error.status === 401) {
      this.stalled = true;
      this.store();
      this.show();
      changed();
      if (this.active()) sender!.onSignedOut();
      return;
    }
    this.stalled = false;
    this.failures = 0;
    const stored = (error.details as { line?: StoredLine } | null)?.line;
    if (error.code === "line_changed" && stored) {
      // The first version of a line is always from here, as its id is.
      const own = line.tries.some((t) => !t.deleted && stored.version === t.version + 1 && (t.version === 0 || says(stored, t.values)));
      if (own) {
        line.version = stored.version;
        line.tries = [];
      } else line.problem = { code: error.code, error, stored };
    } else if (error.code === "line_deleted" && line.deleted) {
      this.confirm(line.id, null);
      this.lines = this.lines.filter((l) => l !== line);
    } else line.problem = { code: error.code, error };
    if (line.problem && this.active()) sender!.onRefused(this.receiptId);
    this.update();
  }

  private show(): void {
    const lines = this.lines.map(({ broken: _broken, tries, ...line }): PendingLine => ({
      ...line,
      maybeStored: line.version > 0 || tries.length > 0,
      state: line.problem ? "attention" : this.stalled ? "unsaved" : "saving",
    }));
    this.shown = { lines, stalled: this.stalled, costLost: [...this.costLost] };
  }

  private store(): void {
    const key = keyOf(this.userId, this.receiptId);
    try {
      if (this.lines.length === 0) return sessionStorage.removeItem(key);
      sessionStorage.setItem(
        key,
        JSON.stringify(
          this.lines.map(({ id, version, deleted, product: { id: product, name, unit_type, track_expiry }, values, tries, costLost }) => ({
            id, version, deleted, product: { id: product, name, unit_type, track_expiry }, values: withoutCost(values),
            tries: tries.map((t) => ({ ...t, values: withoutCost(t.values) })),
            costLost: costLost || values.pack_cost_minor !== undefined,
          })),
        ),
      );
    } catch {
      // Full, or not allowed: the lines are still in memory, and the browser asks before closing.
    }
  }

  private load(): Line[] {
    try {
      const kept = JSON.parse(sessionStorage.getItem(keyOf(this.userId, this.receiptId)) ?? "[]") as Omit<Line, "problem" | "broken">[];
      return kept.map((l) => ({ ...l, problem: null, broken: 0 }));
    } catch {
      return [];
    }
  }
}

/** The queue of one delivery for this user, with what a reload left in the browser. */
export function lineQueue(userId: string, receiptId: string): LineQueue {
  const key = keyOf(userId, receiptId);
  let queue = queues.get(key);
  if (!queue) {
    queue = new LineQueue(userId, receiptId);
    queues.set(key, queue);
    all = [...queues.values()].flatMap((q) => q.snapshot().lines.map((l) => ({ ...l, receiptId: q.receiptId })));
  }
  return queue;
}

const storedKeys = () => {
  try {
    return Object.keys(sessionStorage).filter((k) => k.startsWith(PREFIX));
  } catch {
    return [];
  }
};

export function retryAll(): void {
  for (const queue of [...queues.values()]) queue.retry();
}

/** Sends this user's lines, those of an earlier page included, until the returned function is called. */
export function startSending(to: Sender): () => void {
  sender = to;
  for (const key of storedKeys()) {
    const [userId, receiptId] = key.slice(PREFIX.length).split(":");
    if (userId === to.userId) lineQueue(userId, receiptId);
  }
  const visible = () => document.visibilityState === "visible" && retryAll();
  window.addEventListener("online", retryAll);
  window.addEventListener("focus", retryAll);
  document.addEventListener("visibilitychange", visible);
  changed();
  retryAll();
  return () => {
    window.removeEventListener("online", retryAll);
    window.removeEventListener("focus", retryAll);
    document.removeEventListener("visibilitychange", visible);
    if (sender === to) sender = null;
    for (const queue of queues.values()) queue.rest();
  };
}

/** Another user signs in: nobody else's lines stay in this browser. */
export function forgetPendingLines(exceptOf?: string): void {
  for (const queue of [...queues.values()]) if (queue.userId !== exceptOf) queue.close();
  for (const key of storedKeys()) {
    if (exceptOf === undefined || !key.startsWith(`${PREFIX}${exceptOf}:`)) sessionStorage.removeItem(key);
  }
  changed();
}

export function subscribePending(tell: () => void): () => void {
  listeners.add(tell);
  return () => listeners.delete(tell);
}
/** Every pending line of whoever's queues are open, for the notice on other pages. */
export const allPending = () => all;
