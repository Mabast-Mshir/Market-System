import { useEffect, useId, useRef, type ReactNode } from "react";
import { createPortal } from "react-dom";

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/**
 * A truly modal dialog. It renders in a portal over a backdrop that absorbs clicks, makes the
 * rest of the page inert, moves focus inside (to the element marked data-autofocus, else the
 * dialog itself), traps Tab and Shift+Tab, closes on Escape from anywhere, and returns focus to
 * the element that opened it. (jsdom has no <dialog>.showModal, so this is built from an overlay.)
 */
export function Dialog({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const titleId = useId();
  const hostRef = useRef<HTMLDivElement | null>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  if (hostRef.current === null && typeof document !== "undefined") {
    hostRef.current = document.createElement("div");
  }

  useEffect(() => {
    const host = hostRef.current!;
    const opener = document.activeElement as HTMLElement | null;
    document.body.append(host);

    // Everything else on the page is inert: no clicks, no focus, hidden from screen readers.
    const background = [...document.body.children].filter((el) => el !== host) as HTMLElement[];
    const saved = background.map((el) => ({ el, inert: el.hasAttribute("inert"), hidden: el.getAttribute("aria-hidden") }));
    for (const el of background) {
      el.setAttribute("inert", "");
      el.setAttribute("aria-hidden", "true");
    }

    const dialog = dialogRef.current!;
    (dialog.querySelector<HTMLElement>("[data-autofocus]") ?? dialog).focus();

    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") {
        e.preventDefault();
        onCloseRef.current();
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
    document.addEventListener("keydown", onKeyDown, true);

    return () => {
      document.removeEventListener("keydown", onKeyDown, true);
      for (const { el, inert, hidden } of saved) {
        if (!inert) el.removeAttribute("inert");
        if (hidden === null) el.removeAttribute("aria-hidden");
        else el.setAttribute("aria-hidden", hidden);
      }
      host.remove();
      if (opener?.isConnected) opener.focus();
    };
  }, []);

  if (hostRef.current === null) return null;
  return createPortal(
    <div className="dialog-backdrop">
      <div ref={dialogRef} role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1} className="panel dialog">
        <h2 id={titleId}>{title}</h2>
        {children}
      </div>
    </div>,
    hostRef.current,
  );
}
