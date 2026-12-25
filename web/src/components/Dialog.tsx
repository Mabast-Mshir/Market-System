import { useId, useLayoutEffect, useRef, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

type Entry = {
  host: HTMLElement;
  dialog: () => HTMLElement | null;
  onClose: () => void;
  opener: HTMLElement | null;
};

// Open dialogs, oldest first. Only the last one is interactive; the page and every lower
// dialog are inert. All attribute changes are recomputed from this stack, so dialogs may
// close in any order (or unmount together) without leaving the page hidden.
const stack: Entry[] = [];
let pageOriginals: Map<HTMLElement, { inert: boolean; hidden: string | null }> | null = null;

function setBlocked(el: HTMLElement, blocked: boolean) {
  if (blocked) {
    el.setAttribute("inert", "");
    el.setAttribute("aria-hidden", "true");
  } else {
    el.removeAttribute("inert");
    el.removeAttribute("aria-hidden");
  }
}

function sync() {
  if (stack.length === 0) {
    for (const [el, o] of pageOriginals ?? []) {
      if (o.inert) el.setAttribute("inert", "");
      else el.removeAttribute("inert");
      if (o.hidden === null) el.removeAttribute("aria-hidden");
      else el.setAttribute("aria-hidden", o.hidden);
    }
    pageOriginals = null;
    document.removeEventListener("keydown", onKeyDown, true);
    return;
  }
  for (const el of pageOriginals?.keys() ?? []) setBlocked(el, true);
  stack.forEach((e, i) => setBlocked(e.host, i < stack.length - 1));
}

function onKeyDown(e: KeyboardEvent) {
  const top = stack[stack.length - 1];
  const dialog = top?.dialog();
  if (!top || !dialog) return;
  if (e.key === "Escape") {
    e.preventDefault();
    top.onClose();
    return;
  }
  if (e.key !== "Tab") return;
  const items = [...dialog.querySelectorAll<HTMLElement>(FOCUSABLE)];
  if (items.length === 0) {
    e.preventDefault();
    dialog.focus();
    return;
  }
  const first = items[0];
  const last = items[items.length - 1];
  const active = document.activeElement;
  if (!dialog.contains(active)) {
    e.preventDefault();
    (e.shiftKey ? last : first).focus();
  } else if (e.shiftKey && (active === first || active === dialog)) {
    e.preventDefault();
    last.focus();
  } else if (!e.shiftKey && active === last) {
    e.preventDefault();
    first.focus();
  }
}

function open(entry: Entry) {
  if (stack.length === 0) {
    pageOriginals = new Map(
      ([...document.body.children] as HTMLElement[])
        .filter((el) => el !== entry.host)
        .map((el) => [el, { inert: el.hasAttribute("inert"), hidden: el.getAttribute("aria-hidden") }] as const),
    );
    document.addEventListener("keydown", onKeyDown, true);
  }
  stack.push(entry);
  sync();
  const dialog = entry.dialog()!;
  (dialog.querySelector<HTMLElement>("[data-autofocus]") ?? dialog).focus();
}

function close(entry: Entry) {
  const index = stack.indexOf(entry);
  if (index === -1) return;
  const wasTop = index === stack.length - 1;
  stack.splice(index, 1);
  entry.host.remove();
  sync();
  if (!wasTop) return; // a lower dialog closing must not steal focus from the top one
  if (entry.opener?.isConnected && !entry.opener.closest("[inert]")) entry.opener.focus();
  else stack[stack.length - 1]?.dialog()?.focus();
}

/**
 * A truly modal dialog. It renders in a portal over a backdrop that absorbs clicks, makes the
 * rest of the page (and any dialog beneath it) inert, moves focus inside (to the element marked
 * data-autofocus, else the dialog itself), traps Tab and Shift+Tab, closes the top dialog on
 * Escape from anywhere, and returns focus to the element that opened it. Dialogs may nest.
 * (jsdom has no <dialog>.showModal, so this is built from an overlay.)
 *
 * With `side` it is a drawer at the inline start of the page (the right in Arabic), with a close
 * button, and a click on the backdrop closes it too.
 */
export function Dialog({ title, onClose, side = false, children }: {
  title: string;
  onClose: () => void;
  side?: boolean;
  children: ReactNode;
}) {
  const { t } = useTranslation();
  const titleId = useId();
  const hostRef = useRef<HTMLDivElement | null>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  if (hostRef.current === null && typeof document !== "undefined") {
    hostRef.current = document.createElement("div");
  }

  // Before the effects of the children: they find themselves on the page.
  useLayoutEffect(() => {
    const host = hostRef.current!;
    document.body.append(host);
    const entry: Entry = {
      host,
      dialog: () => dialogRef.current,
      onClose: () => onCloseRef.current(),
      opener: document.activeElement as HTMLElement | null,
    };
    open(entry);
    return () => close(entry);
  }, []);

  if (hostRef.current === null) return null;
  return createPortal(
    <div
      className={side ? "dialog-backdrop dialog-backdrop--side" : "dialog-backdrop"}
      onClick={side ? (e) => e.target === e.currentTarget && onClose() : undefined}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        className={side ? "panel dialog dialog--side" : "panel dialog"}
      >
        {side ? (
          <div className="dialog__head">
            <h2 id={titleId}>{title}</h2>
            <button type="button" className="btn" onClick={onClose}>{t("app.close")}</button>
          </div>
        ) : (
          <h2 id={titleId}>{title}</h2>
        )}
        {children}
      </div>
    </div>,
    hostRef.current,
  );
}
