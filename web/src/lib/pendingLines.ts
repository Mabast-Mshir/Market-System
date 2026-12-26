import { ApiError, apiFetch } from "../api/client";
import type { components } from "../api/schema";
import { recheck, type Meaning, type Remembered } from "./knownCodes";
import { momentNow, msSince, type Moment } from "./moment";
import { TabLock, type TabState } from "./tabLock";
import { timeoutSignal } from "./timeoutSignal";

/**
 * The lines of deliveries, and the entries of stock counts, that the server has not confirmed yet.
 * A stockroom has poor signal, so a line is shown at once and sent from here until there is an answer: also while the user is on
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
 *
 * An entry of a stock count is simpler (`COUNTS` below): it is never edited or removed, only added,
 * or put in the place of others. So its request is always the same one, and a refusal says for
 * certain that it is not recorded. The server judges it by the stock of when it was counted, so an
 * entry that had to wait says how old it is (`age`).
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
export type StoredEntry = components["schemas"]["CountEntryOut"];
export type Area = StoredEntry["area"];
/** What someone found. `replaces`: the entries of the product in this area that it takes the place
 *  of. `after`: those among them, or beside them, that had no answer when it was made. */
export type EntryValues = { product_id: string; area: Area; quantity: number; replaces?: string[]; after?: string[] };
/** A line that was saved on the word of this browser's memory. Once the server was asked and said
 *  something else, `differs` has what the code means there. */
export type Check = Remembered & { lineId: string; differs?: { now: Meaning } };
export type LineState = "saving" | "unsaved" | "attention";

type Try<V> = { version: number; values: V; deleted: boolean };
type Line<V> = {
  id: string;
  version: number;
  deleted: boolean; // to be removed on the server
  product: LineProduct;
  values: V;
  problem: Problem | null;
  tries: Try<V>[];
  /** When it was counted, if that matters. */
  when?: Moment;
  /** A cost was typed, and the reload dropped it: costs are never stored in the browser. */
  costLost: boolean;
  /** Times in a row that the server failed on this very line. */
  broken: number;
  /** Times in a row that this line got no answer. */
  unanswered: number;
  /** From a tab that was not the one at work: perhaps older than what the server has. */
  copied: boolean;
};
export type PendingLine<V = LineValues> = Readonly<Omit<Line<V>, "broken" | "unanswered" | "copied" | "tries">> & {
  state: LineState;
  /** Whether the server may have it, in some version. */
  maybeStored: boolean;
};
export type PendingEntry = PendingLine<EntryValues>;
export type Snapshot<V = LineValues> = {
  lines: readonly PendingLine<V>[];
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
  /** The same of stock counts. */
  counts?: {
    /** `replaces`: what it took the place of. */
    onConfirmed: (countId: string, entryId: string, entry: StoredEntry | null, replaces: readonly string[]) => void;
    onRefused: (countId: string) => void;
  };
};

/** What the lines belong to, and how they are sent. */
type Kind<V, S> = {
  /** In front of the document's id wherever that has to tell the kind. */
  tag: string;
  page: (id: string) => string;
  send: (id: string, lineId: string, attempt: Try<V>, signal: AbortSignal, age: number) => Promise<S | undefined>;
  confirmed: (to: Sender, id: string, lineId: string, line: S | null, sent?: V) => void;
  refused: (to: Sender, id: string) => void;
  versionOf: (line: S) => number;
  /** What of the values may be stored in the browser, and whether that leaves a cost out. */
  kept: (values: V) => V;
  costIn: (values: V) => boolean;
  /** Whether the stored line says what was sent. */
  says: (line: S, sent: V) => boolean;
  /** Every refusal means that this very line is not recorded. */
  final: boolean;
  /** The lines that a line takes the place of. */
  replaces: (values: V) => readonly string[];
  /** When the line was made void since, by someone who knew it. */
  voided: (line: S) => string | null;
};

const DELIVERIES: Kind<LineValues, StoredLine> = {
  tag: "",
  page: (id) => `/goods-in/${id}`,
  send: (id, lineId, { version, values, deleted }, signal) => {
    const path = `/api/goods-in/${id}/lines/${lineId}`;
    return deleted
      ? apiFetch<undefined>(`${path}?version=${version}`, { method: "DELETE", signal })
      : apiFetch<StoredLine>(path, { method: "PUT", json: { version, ...values }, signal });
  },
  confirmed: (to, id, lineId, line) => to.onConfirmed(id, lineId, line),
  refused: (to, id) => to.onRefused(id),
  versionOf: (line) => line.version,
  kept: ({ pack_size: _size, pack_cost_minor: _cost, ...rest }) => rest,
  costIn: (values) => values.pack_cost_minor !== undefined,
  // A cost dropped by a reload cannot be compared.
  says: (line, sent) =>
    line.product_id === sent.product_id && line.quantity === sent.quantity &&
    line.damaged_quantity === sent.damaged_quantity && line.lot_code === sent.lot_code &&
    line.expiry_date === sent.expiry_date &&
    (sent.pack_cost_minor === undefined || (line.pack_cost_minor === sent.pack_cost_minor && line.pack_size === sent.pack_size)),
  final: false,
  replaces: () => [],
  voided: () => null,
};

const COUNTS: Kind<EntryValues, StoredEntry> = {
  tag: "count.",
  page: (id) => `/stock/counts/${id}`,
  send: (id, entryId, { values }, signal, age) =>
    apiFetch<StoredEntry>(`/api/stock-counts/${id}/entries/${entryId}`, { method: "PUT", json: { ...values, age_seconds: age }, signal }),
  confirmed: (to, id, entryId, entry, sent) => to.counts?.onConfirmed(id, entryId, entry, sent?.replaces ?? []),
  refused: (to, id) => to.counts?.onRefused(id),
  versionOf: () => 1,
  kept: (values) => values,
  costIn: () => false,
  says: () => true,
  final: true,
  replaces: (values) => values.replaces ?? [],
  voided: (entry) => entry.replaced_at,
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
/** An entry sent within this time was sent at once. */
const AT_ONCE_MS = 500;
/** How long ago a line was typed, in seconds. */
function ageOf({ when }: { when?: Moment }): number {
  const ms = when ? msSince(when) : 0;
  return ms < AT_ONCE_MS ? 0 : Math.round(ms) / 1000;
}
const EMPTY: Snapshot<never> = { lines: [], stalled: false, costLost: [], notKept: false, checks: [], tab: "free", finishing: false, finishProblem: null };

let sender: Sender | null = null;
type AnyQueue = LineQueue<LineValues, StoredLine> | LineQueue<EntryValues, StoredEntry>;
const queues = new Map<string, AnyQueue>();
const listeners = new Set<() => void>();
/** `page`: that of the document it belongs to; `of`: which kind that is. */
type Somewhere = { id: string; state: LineState; page: string; of: "delivery" | "count" };
let all: readonly Somewhere[] = [];

const keyOf = (userId: string, receiptId: string) => `${PREFIX}${userId}:${receiptId}`;
const checkKeyOf = (userId: string, receiptId: string) => `${CHECK_PREFIX}${userId}:${receiptId}`;
const draftKeyOf = (userId: string, receiptId: string) => `${DRAFT_PREFIX}${userId}:${receiptId}`;
const unknown = (e: ApiError) =>
  e.status === 0 || e.status >= 500 || e.code === "invalid_response" || e.status === 408 || e.status === 429;

function gather() {
  all = [...queues.values()].flatMap((q) =>
    q.snapshot().lines.map(({ id, state }): Somewhere => ({ id, state, page: q.page, of: q.receiptId.startsWith(COUNTS.tag) ? "count" : "delivery" })));
}
function changed() {
  gather();
  for (const tell of [...listeners]) tell();
}

type Kept<V> = Omit<Line<V>, "problem" | "broken" | "unanswered" | "copied">;

const pauseAfter = (failures: number) => PAUSES[Math.min(failures, PAUSES.length) - 1];

function sessionOf(): Storage | null {
  try {
    return sessionStorage;
  } catch {
    return null;
  }
}

export class LineQueue<V extends { product_id: string } = LineValues, S = StoredLine> {
  private lines: Line<V>[];
  private costLost: string[] = [];
  private sending = false;
  private closed = false;
  private stalled = false;
  private failures = 0;
  /** The connection came back during a request, which may be lost all the same. */
  private hurry = false;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private shown: Snapshot<V> = EMPTY;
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
  private copied: readonly { line: Line<V>; values: V; deleted: boolean }[] = [];

  /** `receiptId`: the document's id, with the tag of its kind. */
  constructor(
    readonly userId: string,
    readonly receiptId: string,
    private readonly storage: Storage | null = sessionOf(),
    private readonly kind: Kind<V, S> = DELIVERIES as unknown as Kind<V, S>,
  ) {
    this.lines = this.load();
    this.checks = this.loadChecks();
    this.lock = new TabLock(keyOf(userId, receiptId), {
      changed: () => this.update(),
      copy: () => {
        this.copied = this.lines.map((line) => ({ line, values: line.values, deleted: line.deleted }));
        return this.kept();
      },
      adopt: (copy) => this.adopt(copy as Kept<V>[]),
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
        const given = all as { lines: Line<V>[]; draft: unknown; mine: Map<string, Set<number>>; costLost: string[]; checks?: Check[] };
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

  snapshot(): Snapshot<V> {
    return this.shown;
  }

  get docId(): string {
    return this.receiptId.slice(this.kind.tag.length);
  }
  get page(): string {
    return this.kind.page(this.docId);
  }

  /** Saves a line, counted `when` (now, if left out): a new one, or with `base` an edit of the one read or shown as that version. */
  put(product: LineProduct, values: V, base?: LineRef, when?: Moment): string {
    const id = base?.id ?? crypto.randomUUID();
    const line = this.lines.find((l) => l.id === id);
    if (line) Object.assign(line, { product, values, deleted: false, problem: null, broken: 0, costLost: false });
    else this.lines.push(this.fresh(id, base ? this.versionNow(base) : 0, product, values, when));
    this.costLost = this.costLost.filter((l) => l !== id);
    this.update();
    return id;
  }

  /**
   * Saves a line that takes the place of others, and gives up `unsent`, those of them that never
   * left. In one step, as any other change may send one of them. What was sent after all is named.
   */
  putInstead(product: LineProduct, values: V & { replaces: string[] }, unsent: readonly string[], when?: Moment): string {
    const left = this.lines.filter((l) => unsent.includes(l.id) && l.tries.length > 0).map((l) => l.id);
    this.lines = this.lines.filter((l) => !unsent.includes(l.id) || left.includes(l.id));
    this.checks = this.checks.filter((c) => !unsent.includes(c.lineId));
    return this.put(product, { ...values, replaces: [...values.replaces, ...left] }, undefined, when);
  }

  /** Removes a line of the delivery, or gives up one that is still pending. */
  remove(product: LineProduct, base: LineRef, values: V): void {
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
    this.confirm(id, stored as S);
    this.drop(id);
  }

  /** The line was deleted: what the clerk has goes in as a new one. */
  addAgain(id: string): string {
    const line = this.find(id);
    if (!line) return id;
    const again = this.fresh(crypto.randomUUID(), 0, line.product, line.values);
    again.costLost = line.costLost;
    if (line.when) again.when = line.when; // it was counted then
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

  private fresh(id: string, version: number, product: LineProduct, values: V, when?: Moment): Line<V> {
    return { id, version, deleted: false, product, values, problem: null, tries: [], costLost: false, broken: 0, unanswered: 0, copied: false, ...(this.kind.final ? { when: when ?? momentNow() } : {}) };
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
  private adopt(copies: Kept<V>[]) {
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

  private confirm(id: string, line: S | null, sent?: V) {
    if (this.active()) this.kind.confirmed(sender!, this.docId, id, line, sent);
  }

  private run(now = false): void {
    if (this.sending || !this.active() || this.lock.state !== "mine") return;
    const waiting = this.lines.filter((l) => !l.problem);
    // In order; but one that got no answer several times goes after the others.
    const line = waiting.find((l) => l.unanswered < PASS_AFTER) ?? waiting.reduce<Line<V> | undefined>((a, b) => (a && a.unanswered <= b.unanswered ? a : b), undefined);
    clearTimeout(this.timer);
    if (!line) return;
    if (!now && line.unanswered >= PASS_AFTER) {
      this.timer = setTimeout(() => this.run(true), pauseAfter(line.unanswered) * 1000);
      return;
    }
    void this.send(line);
  }

  private async send(line: Line<V>): Promise<void> {
    const attempt: Try<V> = { version: line.version, values: line.values, deleted: line.deleted };
    line.tries.push(attempt); // stored before it leaves: the page may close before the answer
    this.sending = true;
    this.store();
    this.show();
    let answer: S | undefined;
    let error: ApiError | null = null;
    try {
      // A weak signal can leave a request hanging.
      answer = await this.kind.send(this.docId, line.id, attempt, timeoutSignal(TIMEOUT_MS), ageOf(line));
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

  private saved(line: Line<V>, attempt: Try<V>, answer: S | null): void {
    this.stalled = false;
    this.failures = 0;
    // It had failed before: the connection is back, for the others too.
    if (line.unanswered > 0) for (const other of this.lines) other.unanswered = 0;
    line.copied = false;
    if (answer) this.own(line.id, this.kind.versionOf(answer));
    const since = answer && this.kind.voided(answer);
    this.confirm(line.id, since ? null : answer, attempt.values);
    // What it replaced is settled with it, answered or not.
    const settled = this.kind.replaces(attempt.values);
    if (settled.length > 0) this.lines = this.lines.filter((l) => !settled.includes(l.id));
    if (since && !this.replacedHere(line.id)) {
      line.tries = [];
      line.problem = { code: "entry_replaced", error: new ApiError(409, "entry_replaced", "", { reason: "unknown", at: since, number: null }) };
      if (this.active()) this.kind.refused(sender!, this.docId);
    } else if (line.values === attempt.values && line.deleted === attempt.deleted) {
      if (line.costLost && !line.deleted) this.costLost.push(line.id);
      this.lines = this.lines.filter((l) => l !== line);
    } else if (answer) {
      line.version = this.kind.versionOf(answer); // edited meanwhile: that goes out next
      line.tries = [];
    }
    this.update();
  }

  private failed(line: Line<V>, attempt: Try<V>, error: ApiError, hurry: boolean): void {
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
        !t.deleted && stored.version === t.version + 1 && ((t.version === 0 && !line.copied) || this.kind.says(stored as S, t.values)));
      if (own) {
        this.own(line.id, stored.version);
        line.version = stored.version;
        line.tries = [];
      } else line.problem = { code: error.code, error, stored };
    } else if ((error.code === "line_deleted" && line.deleted) || (error.code === "entry_replaced" && this.replacedHere(line.id))) {
      this.confirm(line.id, null);
      this.lines = this.lines.filter((l) => l !== line);
    } else line.problem = { code: error.code, error };
    if (this.kind.final && error.status !== 403) line.tries = []; // no earlier try was recorded either
    if (line.problem && this.active()) this.kind.refused(sender!, this.docId);
    this.update();
  }

  /** The clerk replaced it here, and need not be told that it was not used. */
  private replacedHere(id: string): boolean {
    return this.lines.some((l) => this.kind.replaces(l.values).includes(id));
  }

  private show(): void {
    const lines = this.lines.map(({ broken: _broken, copied: _copied, unanswered, tries, ...line }): PendingLine<V> => ({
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
  private kept(): Kept<V>[] {
    const { kept, costIn } = this.kind;
    return this.lines.map(({ id, version, deleted, product, values, tries, costLost, when }) => ({
      id, version, deleted, values: kept(values), ...(when ? { when } : {}),
      product: { id: product.id, name: product.name, unit_type: product.unit_type, track_expiry: product.track_expiry },
      tries: tries.map((t) => ({ ...t, values: kept(t.values) })),
      costLost: costLost || costIn(values),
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

  private load(): Line<V>[] {
    try {
      const kept = JSON.parse(this.storage?.getItem(keyOf(this.userId, this.receiptId)) ?? "[]") as Kept<V>[];
      return kept.map((l) => ({ ...l, problem: null, broken: 0, unanswered: 0, copied: false }));
    } catch {
      return [];
    }
  }
}

function queueOf<Q extends AnyQueue>(userId: string, receiptId: string, make: () => Q): Q {
  const key = keyOf(userId, receiptId);
  let queue = queues.get(key) as Q | undefined;
  if (!queue) {
    queue = make();
    queues.set(key, queue);
    gather();
  }
  return queue;
}
/** The queue of one delivery for this user, with what a reload left in the browser. */
export const lineQueue = (userId: string, receiptId: string): LineQueue =>
  queueOf(userId, receiptId, () => new LineQueue(userId, receiptId));
export type EntryQueue = LineQueue<EntryValues, StoredEntry>;
/** The same of a stock count. */
export function entryQueue(userId: string, countId: string): EntryQueue {
  const tagged = COUNTS.tag + countId;
  return queueOf(userId, tagged, () => new LineQueue(userId, tagged, undefined, COUNTS));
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
    if (userId !== to.userId) continue;
    if (receiptId.startsWith(COUNTS.tag)) entryQueue(userId, receiptId.slice(COUNTS.tag.length));
    else lineQueue(userId, receiptId);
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
