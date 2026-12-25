import { readDate } from "../features/goods-in/lines";
import { toAscii } from "../features/stock/quantity";

/** A code that is heard outside the scan box: so many digits, and nothing but digits. */
const LENGTH = 8;
/** The longest pause between its keys, but for one stall, and before Enter. */
const GAP_MS = 100;
const STALL_MS = 500;
/** Fewer digits before a pause are a number someone typed, and not the beginning of the code. */
const STALL_AFTER = 3;
const ENTER_MS = 200;
/** A date in its fields is a scan only at a speed that no fingers reach. */
const DATE_GAP_MS = 30;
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

/** Characters that followed each other closely, and what they changed. */
type Run = {
  code: string;
  /** The longest pause in it, the stall left out. */
  gap: number;
  stalled: boolean;
  /** Not only digits: typing, up to the next pause. */
  typing: boolean;
  last: number;
  origin: Element | null;
  before: Map<Field, string>;
  undo: (() => void) | undefined;
};

const isDate = (code: string) =>
  (code.length === 6 || code.length === 8) && Boolean(readDate({ d: code.slice(0, 2), m: code.slice(2, 4), y: code.slice(4) }));

/**
 * Hears a barcode scanner that works as a keyboard, wherever the focus is: a long run of quick
 * digits, ended by Enter. The fields it was typed into get back what they held before its first
 * key, and its Enter neither submits a form nor presses a button. Everything else is typing, and
 * is left alone: a short code or one with letters is taken only in the scan box. The times are
 * those of the key events, so a page that is slow to handle them does not matter.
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
  function isScan({ code, gap, stalled, typing, last, origin }: Run, enter: number): boolean {
    if (typing || code.length < LENGTH || enter - last > ENTER_MS) return false;
    const typedDate = origin?.closest("[data-date-field]") && isDate(code) && (stalled || gap > DATE_GAP_MS);
    return !typedDate;
  }
  function enter(e: KeyboardEvent) {
    const at = e.timeStamp;
    const done = run;
    run = null;
    const target = box?.();
    if (target && document.activeElement === target) return;
    if (done && isScan(done, at)) {
      stop(e);
      ended = at;
      restore(done);
      onScan(done.code);
    } else if (at - ended <= AFTER_MS) stop(e);
  }
  function key(e: KeyboardEvent) {
    if (e.isComposing) return;
    if (e.key === "Enter") return enter(e);
    const plain = e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey && !e.repeat;
    if (!plain) run = null;
    else {
      const at = e.timeStamp;
      const pause = run ? at - run.last : Infinity;
      if (run && (pause <= GAP_MS || (pause <= STALL_MS && !run.stalled && !run.typing && run.code.length >= STALL_AFTER))) {
        if (pause <= GAP_MS) run.gap = Math.max(run.gap, pause);
        else run.stalled = true;
      } else run = { code: "", gap: 0, stalled: false, typing: false, last: at, origin: document.activeElement, before: new Map(), undo: begin?.() };
      run.code += toAscii(e.key);
      run.typing ||= !/^\d$/.test(toAscii(e.key));
      run.last = at;
    }
    if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) onKey?.(e); // may move the focus to where it should land
    const el = document.activeElement;
    if (run && editable(el) && !run.before.has(el)) run.before.set(el, el.value);
  }
  const pointer = () => void (run = null); // the user is about something else
  document.addEventListener("keydown", key, true);
  document.addEventListener("pointerdown", pointer, true);
  return () => {
    document.removeEventListener("keydown", key, true);
    document.removeEventListener("pointerdown", pointer, true);
  };
}
