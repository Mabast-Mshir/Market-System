/**
 * How a scanner types. Bluetooth ones have uneven gaps, so a longer code may have pauses that a
 * person could also make; a short one must come at a speed nobody types at.
 */
const GAP_MS = 100;
const TIGHT_GAP_MS = 50;
const LENGTH = 6;
const TIGHT_LENGTH = 3;
const ENTER_MS = 200;
/** A code may stall once in the middle: its first part, at least this long, belongs to the rest. */
const STALL_MS = 500;
/** Some scanners end with two Enters. */
const AFTER_MS = 100;

export const editable = (el: Element | null): el is HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement =>
  el instanceof HTMLTextAreaElement || el instanceof HTMLSelectElement ||
  (el instanceof HTMLInputElement && !["checkbox", "radio", "button", "submit"].includes(el.type));

type Field = HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement;
/** Sets a field as if typed, so that React hears of it. */
function setValue(el: Field, value: string) {
  if (el.value === value) return;
  const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement : el instanceof HTMLSelectElement ? HTMLSelectElement : HTMLInputElement;
  Object.getOwnPropertyDescriptor(proto.prototype, "value")!.set!.call(el, value);
  el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? "change" : "input", { bubbles: true }));
}

/** Keys that followed each other closely, and what they changed. */
type Run = {
  code: string;
  /** The longest pause in it. */
  gap: number;
  last: number;
  origin: Element | null;
  before: Map<Field, string>;
  undo: (() => void) | undefined;
};

/**
 * Hears a barcode scanner that works as a keyboard, wherever the focus is: a run of keys as only
 * a scanner makes it, ended by Enter. The fields it was typed into get back what they held before
 * its first key, and its Enter neither submits a form nor presses a button. The times are those
 * of the key events, so a page that is slow to handle them does not matter.
 *
 * `box` is where codes belong: Enter there is left to its form, which takes the whole text
 * whatever the gaps. `onKey` is called for every key, before the character lands; `begin` when a
 * scan may begin, and what it returns puts the page back if one did.
 */
export function listenForScans(
  onScan: (code: string) => void,
  { box, onKey, begin }: { box?: () => Element | null; onKey?: (e: KeyboardEvent) => void; begin?: () => (() => void) | undefined } = {},
): () => void {
  let run: Run | null = null;
  let ended = -Infinity;

  const stop = (e: KeyboardEvent) => {
    e.preventDefault();
    e.stopImmediatePropagation();
  };
  function restore({ before, origin, undo }: Run) {
    for (const [el, value] of before) setValue(el, value);
    undo?.();
    if (editable(origin) && origin.isConnected && document.activeElement !== origin) origin.focus();
  }
  function isScan({ code, gap, last }: Run, enter: number): boolean {
    const wait = enter - last;
    return (code.length >= LENGTH && gap <= GAP_MS && wait <= ENTER_MS) || (code.length >= TIGHT_LENGTH && gap <= TIGHT_GAP_MS && wait <= TIGHT_GAP_MS);
  }
  function key(e: KeyboardEvent) {
    if (e.key === "Shift" || e.key === "CapsLock" || e.isComposing) return;
    const at = e.timeStamp;
    if (e.key === "Enter") {
      const done = run;
      run = null;
      const target = box?.();
      if (target && document.activeElement === target && (!done || [...done.before.keys()].every((el) => el === target))) return;
      if (done && isScan(done, at)) {
        stop(e);
        ended = at;
        restore(done);
        onScan(done.code);
      } else if (at - ended <= AFTER_MS) stop(e);
      return;
    }
    if (e.key.length !== 1 || e.ctrlKey || e.metaKey || e.altKey || e.repeat) {
      run = null;
      return;
    }
    const pause = run ? at - run.last : Infinity;
    const stalled = run !== null && pause > GAP_MS && pause <= STALL_MS && run.code.length >= TIGHT_LENGTH;
    if (run && (pause <= GAP_MS || stalled)) {
      run.code += e.key;
      if (!stalled) run.gap = Math.max(run.gap, pause);
    } else {
      run = { code: e.key, gap: 0, last: at, origin: document.activeElement, before: new Map(), undo: begin?.() };
    }
    run.last = at;
    onKey?.(e); // may move the focus to where the character should land
    const el = document.activeElement;
    if (editable(el)) {
      if (!run.before.has(el)) run.before.set(el, el.value);
    } else if (e.key === " " && run.code.length > 1) e.preventDefault(); // a space would press the button
  }
  document.addEventListener("keydown", key, true);
  return () => document.removeEventListener("keydown", key, true);
}
