/**
 * What several tabs of one browser share, for a test page that plays them all: navigator.locks
 * (exclusive, with ifAvailable) and BroadcastChannel. A tab is known by the order it opened its
 * channel in.
 */
export function fakeTabs() {
  const held = new Map<string, { free: () => void }>();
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
      async request(name: string, _options: { ifAvailable: true }, use: (lock: object | null) => unknown) {
        await Promise.resolve();
        if (held.has(name)) return use(null);
        const gone = new Promise<void>((free) => held.set(name, { free }));
        await Promise.race([gone, use({ name })]);
        held.delete(name);
      },
    },
    /** The page of this tab is gone: it answers nobody any more, though its lock may still be held. */
    kill(tab: number) {
      open[tab].dead = true;
    },
    /** The browser frees the locks of pages that are gone. */
    freeLocks() {
      for (const { free } of held.values()) free();
    },
  };
}
