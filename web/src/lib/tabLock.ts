/**
 * Lets one tab at a time work on something. A duplicated tab starts with a copy of the first one's
 * sessionStorage; if both went on from it, the older copy could undo what the other had saved.
 *
 * The lock is a Web Lock, which the browser frees when its page goes. The tabs also talk to each
 * other: a held lock alone could be that of this very page before it was loaded again, and only an
 * answer proves that another tab is there. A tab that answers hands the lock over with everything
 * that belongs to it. From one that does not (it hangs) the user can take it; should it come back,
 * it finds the lock gone and gives what it has as a copy. Without Web Locks every tab is on its own.
 */
/** `unsure`: someone holds the lock and does not answer. */
export type TabState = "free" | "asking" | "unsure" | "mine" | "elsewhere";
export type Handlers = {
  changed: () => void;
  /** What this tab has, as a copy that may be older than what the other tab knows. */
  copy: () => unknown;
  /** Another tab, not the owner, has this copy. */
  adopt: (copy: unknown) => void;
  /** The owner has seen `copy()`: it is given up here. Returns false if there is more by now. */
  dropCopy: () => boolean;
  /** Everything there is, as this tab gives up. */
  handOver: () => unknown;
  /** Everything there is, from the tab that gave up. */
  receive: (all: unknown) => void;
  /** The lock was taken without an answer: what is here may be an old copy. */
  taken: () => void;
};
type Message =
  | { kind: "who" | "give"; from: string; copy?: unknown }
  | { kind: "held" | "given"; to: string; all?: unknown };

/** How long to wait for an answer, and before asking for the lock again. */
const WAIT_MS = 400;
/** So many times without either, and the user is told. */
const TELL_AFTER = 8;

export class TabLock {
  state: TabState = "free";
  private id = Math.random().toString(36).slice(2) + Date.now().toString(36);
  private channel: BroadcastChannel | null = null;
  private free: (() => void) | null = null;
  private tries = 0;
  private timer: ReturnType<typeof setTimeout> | undefined;

  constructor(private readonly name: string, private readonly on: Handlers) {}

  claim(): void {
    if (this.state !== "free") return;
    if (typeof navigator.locks?.request !== "function" || typeof BroadcastChannel !== "function") {
      this.state = "mine";
      return;
    }
    this.state = "asking";
    this.tries = 0;
    this.channel = new BroadcastChannel(this.name);
    this.channel.onmessage = (e: MessageEvent<Message>) => this.hear(e.data);
    this.ask();
  }

  /** The user wants to go on in this tab. */
  takeOver(): void {
    if (this.state === "unsure") return this.request({ steal: true });
    if (this.state !== "elsewhere") return;
    this.tries = 0;
    this.set("asking");
    this.say({ kind: "give", from: this.id });
    this.later(); // the other tab may be closed by now
  }

  release(): void {
    clearTimeout(this.timer);
    this.state = "free";
    this.free?.();
    this.free = null;
    this.channel?.close();
    this.channel = null;
  }

  private set(state: TabState) {
    this.state = state;
    this.on.changed();
  }
  private say(message: Message) {
    this.channel?.postMessage(message);
  }
  private later() {
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.ask(), WAIT_MS);
  }

  private get waiting(): boolean {
    return this.state === "asking" || this.state === "unsure";
  }

  private ask(): void {
    this.request({ ifAvailable: true });
  }

  private request(how: LockOptions): void {
    clearTimeout(this.timer);
    let own = false;
    const use = (lock: Lock | null) => {
      if (!this.waiting) return undefined;
      if (!lock) {
        this.tries += 1;
        if (this.tries >= TELL_AFTER && this.state === "asking") this.set("unsure");
        this.say({ kind: "who", from: this.id, copy: this.on.copy() });
        this.later(); // nobody answers: this page before the reload is still going
        return undefined;
      }
      own = true;
      const held = new Promise<void>((free) => (this.free = free));
      if (how.steal) this.on.taken();
      this.set("mine");
      return held;
    };
    navigator.locks.request(this.name, how, use).catch(() => {
      if (!own) return void (this.waiting && this.set("mine")); // no locks for this page: on its own
      if (this.state !== "mine") return;
      this.free = null; // another tab took it: that one is asked, and gets what is here
      this.tries = 0;
      this.set("asking");
      this.ask();
    });
  }

  private hear(message: Message): void {
    if (this.state === "mine" && message.kind === "who") {
      this.on.adopt(message.copy);
      this.say({ kind: "held", to: message.from });
    } else if (this.state === "mine" && message.kind === "give") {
      const all = this.on.handOver();
      this.free?.();
      this.free = null;
      this.set("elsewhere");
      this.say({ kind: "given", to: message.from, all });
    } else if (this.waiting && message.kind === "held" && message.to === this.id) {
      if (!this.on.dropCopy()) return this.ask(); // something was typed since: that goes there too
      clearTimeout(this.timer);
      this.set("elsewhere");
    } else if (this.waiting && message.kind === "given" && message.to === this.id) {
      this.on.receive(message.all);
      this.ask();
    }
  }
}
