/** Keys closer together than this come from a scanner. People leave twice as long and more. */
const GAP_MS = 50;
/** Shorter ones could be a person's two fingers. */
const MIN_LENGTH = 3;
/** Some scanners end with two Enters, or with a slow one. */
const AFTER_MS = 100;

export const editable = (el: Element | null): el is HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement =>
  el instanceof HTMLTextAreaElement || el instanceof HTMLSelectElement ||
  (el instanceof HTMLInputElement && !["checkbox", "radio", "button", "submit"].includes(el.type));

/** Sets a field as if typed, so that React hears of it. */
function setValue(el: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement, value: string) {
  if (el.value === value) return;
  const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement : el instanceof HTMLSelectElement ? HTMLSelectElement : HTMLInputElement;
  Object.getOwnPropertyDescriptor(proto.prototype, "value")!.set!.call(el, value);
  el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? "change" : "input", { bubbles: true }));
}

/**
 * Hears a barcode scanner that works as a keyboard, wherever the focus is: a burst of keys at a
 * speed nobody types at, ended by Enter. The fields it was typed into get back what they held, and
 * its Enter neither submits a form nor presses a button. The times are those of the key events, so
 * a page that is slow to handle them does not matter.
 *
 * `onKey` is called for every key, before the character lands; `first` if a scan may begin with it.
 */
export function listenForScans(onScan: (code: string) => void, onKey?: (e: KeyboardEvent, first: boolean) => void): () => void {
  let code = "";
  let last = -Infinity;
  let ended = -Infinity;
  let origin: Element | null = null;
  const before = new Map<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement, string>();

  const stop = (e: KeyboardEvent) => {
    e.preventDefault();
    e.stopImmediatePropagation();
  };
  function restore() {
    for (const [el, value] of before) setValue(el, value);
    if (editable(origin) && origin.isConnected && document.activeElement !== origin) origin.focus();
  }
  function key(e: KeyboardEvent) {
    if (e.key === "Shift" || e.key === "CapsLock" || e.isComposing) return;
    const at = e.timeStamp;
    const fast = code !== "" && at - last <= GAP_MS;
    if (e.key === "Enter") {
      const scan = fast && code.length >= MIN_LENGTH ? code : null;
      code = "";
      if (scan !== null) {
        stop(e);
        ended = at;
        restore();
        onScan(scan);
      } else if (at - ended <= AFTER_MS) stop(e);
      return;
    }
    if (e.key.length !== 1 || e.ctrlKey || e.metaKey || e.altKey || e.repeat) {
      code = "";
      return;
    }
    if (!fast) {
      code = "";
      before.clear();
      origin = document.activeElement;
    }
    code += e.key;
    last = at;
    onKey?.(e, !fast); // may move the focus to where the character should land
    const el = document.activeElement;
    if (editable(el)) {
      if (!before.has(el)) before.set(el, el.value);
    } else if (e.key === " " && code.length > 1) e.preventDefault(); // a space would press the button
  }
  document.addEventListener("keydown", key, true);
  return () => document.removeEventListener("keydown", key, true);
}
