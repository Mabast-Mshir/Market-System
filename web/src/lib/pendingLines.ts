import { ApiError, apiFetch } from "../api/client";
import type { components } from "../api/schema";
import { recheck, type Meaning, type Remembered } from "./knownCodes";
import { TabLock, type TabState } from "./tabLock";
import { timeoutSignal } from "./timeoutSignal";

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
 * waits for the clerk's decision and holds up no other; one that gets no answer several times
 * lets the others go first.
 *
 * Only one tab works on a delivery (tabLock.ts). What another tab had is never sent as if it were
 * the newest: the server's version decides, and then the clerk.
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
/** A line that was saved on the word of this browser's memory. Once the server was asked and said
 *  something else, `differs` has what the code means there. */
export type Check = Remembered & { lineId: string; differs?: { now: Meaning } };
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
  /** Times in a row that this line got no answer. */
  unanswered: number;
  /** From a tab that was not the one at work: perhaps older than what the server has. */
  copied: boolean;
};
export type PendingLine = Readonly<Omit<Line, "broken" | "unanswered" | "copied" | "tries">> & {
  state: LineState;
  /** Whether the server may have it, in some version. */
  maybeStored: boolean;
};
export type Snapshot = {
  lines: readonly PendingLine[];
  stalled: boolean;
  costLost: readonly string[];
  /** The browser refuses to store the lines: closing the page loses them. */
  notKept: boolean;
  /** What is not asked yet, or came out different. A code that means the same leaves the list. */
  checks: readonly Check[];
  /** Which tab works on the delivery. */
  tab: TabState;
  /** The delivery is being finished: it takes no more lines. */
  finishing: boolean;
  /** Why finishing did not end as it should, for a page that was opened meanwhile. */
  finishProblem: string | null;
};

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
const DRAFT_PREFIX = "line-draft:";
const CHECK_PREFIX = "code-checks:";
const PAUSES = [2, 4, 8, 15, 30, 60]; // seconds
const TIMEOUT_MS = 20_000;
/** After so many errors of the server itself in a row, a line stops holding up the others. */
const BROKEN_AFTER = 3;
/** After so many tries without an answer, a line lets the others go first. */
const PASS_AFTER = 3;
const EMPTY: Snapshot = { lines: [], stalled: false, costLost: [], notKept: false, checks: [], tab: "free", finishing: false, finishProblem: null };

let sender: Sender | null = null;
const queues = new Map<string, LineQueue>();
const listeners = new Set<() => void>();
let all: readonly (PendingLine & { receiptId: string })[] = [];

const keyOf = (userId: string, receiptId: string) => `${PREFIX}${userId}:${receiptId}`;
const checkKeyOf = (userId: string, receiptId: string) => `${CHECK_PREFIX}${userId}:${receiptId}`;
const draftKeyOf = (userId: string, receiptId: string) => `${DRAFT_PREFIX}${userId}:${receiptId}`;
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

type Kept = Omit<Line, "problem" | "broken" | "unanswered" | "copied">;

function withoutCost({ pack_size: _size, pack_cost_minor: _cost, ...rest }: LineValues): LineValues {
  return rest;
}

const pauseAfter = (failures: number) => PAUSES[Math.min(failures, PAUSES.length) - 1];

function sessionOf(): Storage | null {
  try {
    return sessionStorage;
  } catch {
    return null;
  }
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
  private notKept = false;
  private checks: Check[];
  private checking = false;
  private checkFailures = 0;
  private checkTimer: ReturnType<typeof setTimeout> | undefined;
  private finishing = false;
  private finishProblem: string | null = null;
  private holders = 0;
  /** The versions of each line that came from here, as the server confirmed them. */
  private mine = new Map<string, Set<number>>();
  private lock: TabLock;
  /** The lines of the last `copy()`, to be given up once the other tab has them. */
  private copied: readonly { line: Line; values: LineValues; deleted: boolean }[] = [];

  constructor(readonly userId: string, readonly receiptId: string, private readonly storage: Storage | null = sessionOf()) {
    this.lines = this.load();
    this.checks = this.loadChecks();
    this.lock = new TabLock(keyOf(userId, receiptId), {
      changed: () => this.update(),
      copy: () => {
        this.copied = this.lines.map((line) => ({ line, values: line.values, deleted: line.deleted }));
        return this.kept();
      },
      adopt: (copy) => this.adopt(copy as Kept[]),
      dropCopy: () => {
        const more = this.lines.filter((l) => !this.copied.some((c) => c.line === l && c.values === l.values && c.deleted === l.deleted));
        this.lines = more;
        this.checks = [];
        this.store();
        if (more.length === 0) this.keepDraft(null); // the other tab has its own
        return more.length === 0;
      },
      handOver: () => {
        const all = { lines: this.lines.map((l) => ({ ...l, problem: null })), draft: this.draft(), mine: this.mine, costLost: this.costLost, checks: this.checks };
        this.lines = [];
        this.checks = [];
        this.costLost = [];
        this.keepDraft(null);
        this.store();
        return all;
      },
      receive: (all) => {
        const given = all as { lines: Line[]; draft: unknown; mine: Map<string, Set<number>>; costLost: string[]; checks?: Check[] };
        this.lines = [...given.lines, ...this.lines];
        this.mine = given.mine;
        this.costLost = given.costLost;
        this.checks = given.checks ?? [];
        this.keepDraft(given.draft);
        this.store();
      },
      taken: () => {
        for (const line of this.lines) line.copied = true;
      },
    });
    this.settleLock();
    this.show();
  }

  /** A page works on the delivery, until it calls letGo. */
  hold(): void {
    this.holders += 1;
    this.lock.claim();
    this.update();
  }
  letGo(): void {
    this.holders -= 1;
    setTimeout(() => {
      this.settleLock(); // unless the next page of the same delivery holds it by now
      this.show(); // a page opened later must not find the lock still said to be here
    }, 0);
  }
  /** Work on in this tab: the other one hands over what it has. */
  takeOver(): void {
    this.lock.takeOver();
  }

  /** While the delivery is being finished nobody should add to it. */
  setFinishing(finishing: boolean, problem: string | null = null): void {
    this.finishing = finishing;
    this.finishProblem = problem;
    this.show();
    changed();
  }

  /** What is typed but not saved, to survive a reload. The caller leaves out costs. */
  keepDraft(value: unknown): void {
    const key = draftKeyOf(this.userId, this.receiptId);
    try {
      if (value === null) this.storage?.removeItem(key);
      else this.storage?.setItem(key, JSON.stringify(value));
    } catch {
      try {
        this.storage?.removeItem(key);
      } catch {
        // nothing can be stored here
      }
    }
  }
  draft(): unknown {
    try {
      return JSON.parse(this.storage?.getItem(draftKeyOf(this.userId, this.receiptId)) ?? "null");
    } catch {
      return null;
    }
  }

  /** The version to go on from: past those that were this clerk's own, but not past a colleague's. */
  versionNow({ id, version }: LineRef): number {
    const mine = this.mine.get(id);
    let now = version;
    while (mine?.has(now + 1)) now += 1;
    return now;
  }

  snapshot(): Snapshot {
    return this.shown;
  }

  /** Saves a line: a new one, or with `base` an edit of the one read or shown as that version. */
  put(product: LineProduct, values: LineValues, base?: LineRef): string {
    const id = base?.id ?? crypto.randomUUID();
    const line = this.lines.find((l) => l.id === id);
    if (line) Object.assign(line, { product, values, deleted: false, problem: null, broken: 0, costLost: false });
    else this.lines.push(this.fresh(id, base ? this.versionNow(base) : 0, product, values));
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
      if (!line) this.lines.push((line = this.fresh(base.id, this.versionNow(base), product, values)));
      Object.assign(line, { deleted: true, problem: null, broken: 0 });
    }
    this.checks = this.checks.filter((c) => c.lineId !== base.id);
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
    this.checks = this.checks.map((c) => (c.lineId === id ? { ...c, lineId: again.id } : c));
    this.update();
    return again.id;
  }

  /** Forgets what the clerk typed; what the server has stays, and its codes are still asked about. */
  discard(id: string): void {
    const line = this.find(id);
    const there = line && line.problem?.code !== "line_deleted" && (line.version > 0 || line.tries.length > 0);
    if (!there) this.checks = this.checks.filter((c) => c.lineId !== id);
    this.drop(id);
  }

  /** The line stands on these codes from memory: they are asked about as soon as it can be done. */
  addChecks(lineId: string, codes: readonly Remembered[]): void {
    if (codes.length === 0) return;
    this.checks = [...this.checks.filter((c) => c.lineId !== lineId || !codes.some((n) => n.code === c.code)), ...codes.map((c) => ({ ...c, lineId }))];
    this.update();
  }
  /** The user looked at the line and says that it is right; without an id, nothing matters any more. */
  dropChecks(lineId?: string): void {
    if (this.checks.length === 0) return;
    this.checks = lineId === undefined ? [] : this.checks.filter((c) => c.lineId !== lineId);
    this.update();
  }

  /** The delivery as it was just read has these lines: codes of a line that is neither there nor
   *  pending concern nobody (a colleague removed it), and must not hold up finishing. */
  keepChecksOf(lineIds: readonly string[]): void {
    const kept = this.checks.filter((c) => lineIds.includes(c.lineId) || this.find(c.lineId));
    if (kept.length === this.checks.length) return;
    this.checks = kept;
    this.update();
  }

  /** The user was told that this line's cost was not kept. */
  costSeen(id: string): void {
    this.costLost = this.costLost.filter((l) => l !== id);
    this.update();
  }

  /** Another user is here now: nothing more goes out, and nothing stays. */
  close(): void {
    this.closed = true;
    this.rest();
    this.lines = [];
    this.costLost = [];
    this.checks = [];
    queues.delete(keyOf(this.userId, this.receiptId));
    this.keepDraft(null);
    this.lock.release();
    this.store();
    this.show();
    changed();
  }

  /** Tries now, not after the pause. */
  retry(): void {
    this.failures = 0;
    for (const line of this.lines) line.unanswered = 0;
    this.hurry = this.sending;
    this.checkFailures = 0;
    this.run(true);
    this.runChecks();
  }

  rest(): void {
    clearTimeout(this.timer);
    clearTimeout(this.checkTimer);
  }

  private find(id: string) {
    return this.lines.find((l) => l.id === id);
  }

  private fresh(id: string, version: number, product: LineProduct, values: LineValues): Line {
    return { id, version, deleted: false, product, values, problem: null, tries: [], costLost: false, broken: 0, unanswered: 0, copied: false };
  }

  private drop(id: string) {
    this.lines = this.lines.filter((l) => l.id !== id);
    this.update();
  }

  private update() {
    this.settleLock();
    this.store();
    this.show();
    changed();
    this.run();
    if (this.checkFailures === 0) this.runChecks(); // else its own timer does
  }

  /** Asks about the remembered codes, one at a time. */
  private runChecks(): void {
    clearTimeout(this.checkTimer);
    if (this.checking || !this.active() || this.lock.state !== "mine") return;
    const check = this.checks.find((c) => !c.differs);
    if (!check) return;
    this.checking = true;
    void recheck(check).then(
      (differs) => {
        this.checking = false;
        if (this.closed) return;
        this.checkFailures = 0;
        this.checks = differs ? this.checks.map((c) => (c === check ? { ...c, differs } : c)) : this.checks.filter((c) => c !== check);
        this.update();
      },
      (e: unknown) => {
        this.checking = false;
        if (this.closed || !this.active()) return;
        if (e instanceof ApiError && e.status === 401) return sender!.onSignedOut();
        this.checkFailures += 1;
        this.checkTimer = setTimeout(() => this.runChecks(), pauseAfter(this.checkFailures) * 1000);
      },
    );
  }

  /** Another tab may have the delivery as soon as nothing is left to do here. */
  private settleLock() {
    if (this.closed) return;
    if (this.lines.length > 0 || this.checks.length > 0) this.lock.claim();
    else if (this.holders === 0) this.lock.release();
  }

  /** Lines that only a duplicated tab has. They may be older than what was saved from here. */
  private adopt(copies: Kept[]) {
    const added = copies.filter((c) => !this.find(c.id) && !this.mine.has(c.id));
    if (added.length === 0) return;
    this.lines.push(...added.map((l) => ({ ...l, problem: null, broken: 0, unanswered: 0, copied: true })));
    this.update();
  }

  private own(id: string, version: number) {
    this.mine.set(id, (this.mine.get(id) ?? new Set()).add(version));
  }

  private active(): boolean {
    return !this.closed && sender?.userId === this.userId;
  }

  private confirm(id: string, line: StoredLine | null) {
    if (this.active()) sender!.onConfirmed(this.receiptId, id, line);
  }

  private run(now = false): void {
    if (this.sending || !this.active() || this.lock.state !== "mine") return;
    const waiting = this.lines.filter((l) => !l.problem);
    // In order; but one that got no answer several times goes after the others.
    const line = waiting.find((l) => l.unanswered < PASS_AFTER) ?? waiting.reduce<Line | undefined>((a, b) => (a && a.unanswered <= b.unanswered ? a : b), undefined);
    clearTimeout(this.timer);
    if (!line) return;
    if (!now && line.unanswered >= PASS_AFTER) {
      this.timer = setTimeout(() => this.run(true), pauseAfter(line.unanswered) * 1000);
      return;
    }
    void this.send(line);
  }

  private async send(line: Line): Promise<void> {
    const attempt: Try = { version: line.version, values: line.values, deleted: line.deleted };
    line.tries.push(attempt); // stored before it leaves: the page may close before the answer
    this.sending = true;
    this.store();
    this.show();
    const path = `/api/goods-in/${this.receiptId}/lines/${line.id}`;
    let answer: StoredLine | undefined;
    let error: ApiError | null = null;
    try {
      const signal = timeoutSignal(TIMEOUT_MS); // a weak signal can leave a request hanging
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
    // It had failed before: the connection is back, for the others too.
    if (line.unanswered > 0) for (const other of this.lines) other.unanswered = 0;
    line.copied = false;
    if (answer) this.own(line.id, answer.version);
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
      this.failures += 1;
      line.unanswered += 1;
      const pause = hurry ? 0 : pauseAfter(this.failures);
      this.store();
      this.show();
      changed();
      if (this.active()) this.timer = setTimeout(() => this.run(true), pause * 1000);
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
      // (But a duplicated tab may have gone on from the same one.)
      const own = line.tries.some((t) =>
        !t.deleted && stored.version === t.version + 1 && ((t.version === 0 && !line.copied) || says(stored, t.values)));
      if (own) {
        this.own(line.id, stored.version);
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
    const lines = this.lines.map(({ broken: _broken, copied: _copied, unanswered, tries, ...line }): PendingLine => ({
      ...line,
      maybeStored: line.version > 0 || tries.length > 0,
      state: line.problem ? "attention" : this.stalled || unanswered > 0 ? "unsaved" : "saving",
    }));
    this.shown = {
      lines, stalled: this.stalled, costLost: [...this.costLost],
      notKept: this.notKept, checks: this.checks, tab: this.lock.state, finishing: this.finishing, finishProblem: this.finishProblem,
    };
  }

  /** The lines as they may be stored: no costs, and of the product only what is shown. */
  private kept(): Kept[] {
    return this.lines.map(({ id, version, deleted, product, values, tries, costLost }) => ({
      id, version, deleted, values: withoutCost(values),
      product: { id: product.id, name: product.name, unit_type: product.unit_type, track_expiry: product.track_expiry },
      tries: tries.map((t) => ({ ...t, values: withoutCost(t.values) })),
      costLost: costLost || values.pack_cost_minor !== undefined,
    }));
  }

  private store(): void {
    const key = keyOf(this.userId, this.receiptId);
    this.notKept = false;
    try {
      const checks = checkKeyOf(this.userId, this.receiptId);
      if (this.checks.length === 0) this.storage?.removeItem(checks);
      else this.storage?.setItem(checks, JSON.stringify(this.checks));
      if (this.lines.length === 0) this.storage?.removeItem(key);
      else if (this.storage) this.storage.setItem(key, JSON.stringify(this.kept()));
      else this.notKept = true;
    } catch {
      // Full, or not allowed. An older copy must not come back in place of what is here.
      this.notKept = true;
      try {
        this.storage?.removeItem(key);
      } catch {
        // nothing can be stored here
      }
    }
  }

  private loadChecks(): Check[] {
    try {
      return JSON.parse(this.storage?.getItem(checkKeyOf(this.userId, this.receiptId)) ?? "[]") as Check[];
    } catch {
      return [];
    }
  }

  private load(): Line[] {
    try {
      const kept = JSON.parse(this.storage?.getItem(keyOf(this.userId, this.receiptId)) ?? "[]") as Kept[];
      return kept.map((l) => ({ ...l, problem: null, broken: 0, unanswered: 0, copied: false }));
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
    return Object.keys(sessionStorage).filter((k) => [PREFIX, DRAFT_PREFIX, CHECK_PREFIX].some((p) => k.startsWith(p)));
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
    const [prefix, userId, receiptId] = key.split(":");
    if (`${prefix}:` === DRAFT_PREFIX) continue;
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
    if (exceptOf === undefined || !key.includes(`:${exceptOf}:`)) sessionStorage.removeItem(key);
  }
  changed();
}

export function subscribePending(tell: () => void): () => void {
  listeners.add(tell);
  return () => listeners.delete(tell);
}
/** Every pending line of whoever's queues are open, for the notice on other pages. */
export const allPending = () => all;
