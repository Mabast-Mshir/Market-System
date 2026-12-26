/**
 * What several tabs of one browser share, for a test page that plays them all: navigator.locks
 * (exclusive, with ifAvailable or steal) and BroadcastChannel. A tab is known by the order it opened its
 * channel in.
 */
export function fakeTabs() {
  const held = new Map<string, { free: () => void; fail: (e: Error) => void }>();
  const open: Channel[] = [];
  class Channel {
    onmessage: ((e: { data: unknown }) => void) | null = null;
    dead = false;
    constructor(readonly name: string) {
      open.push(this);
    }
    postMessage(data: unknown) {
      if (this.dead) return;
      const copy = structuredClone(data);
      for (const other of open) if (other !== this && other.name === this.name) queueMicrotask(() => !other.dead && other.onmessage?.({ data: copy }));
    }
    close() {
      this.dead = true;
    }
  }
  return {
    BroadcastChannel: Channel,
    locks: {
      async request(name: string, options: { ifAvailable?: boolean; steal?: boolean }, use: (lock: object | null) => unknown) {
        await Promise.resolve();
        if (options.steal) held.get(name)?.fail(new DOMException("stolen", "AbortError"));
        else if (held.has(name)) return use(null);
        let me!: { free: () => void; fail: (e: Error) => void };
        const gone = new Promise<void>((free, fail) => held.set(name, (me = { free, fail })));
        try {
          await Promise.race([gone, use({ name })]);
        } finally {
          if (held.get(name) === me) held.delete(name);
        }
      },
    },
    /** The page of this tab is gone: it answers nobody any more, though its lock may still be held. */
    kill(tab: number) {
      open[tab].dead = true;
    },
    /** Puts them where the page looks for them. Returns the function that takes them away. */
    install() {
      Object.defineProperty(navigator, "locks", { value: this.locks, configurable: true });
      const before = globalThis.BroadcastChannel;
      Object.assign(globalThis, { BroadcastChannel: Channel });
      return () => {
        Reflect.deleteProperty(navigator, "locks");
        Object.assign(globalThis, { BroadcastChannel: before });
      };
    },
    /** The browser frees the locks of pages that are gone. */
    freeLocks() {
      for (const { free } of held.values()) free();
    },
  };
}
