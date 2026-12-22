import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { Receipt } from "./Receipt";
import type { ReceiptDoc } from "./checkoutApi";

const ROOT_ID = "receipt-print-root";
/** Set on <body> only while a receipt prints; every receipt print rule is scoped to it. */
export const PRINTING_CLASS = "printing-receipt";
const FALLBACK_MS = 60_000;
let current: (() => void) | null = null;

function teardown() {
  current?.();
  current = null;
}

/**
 * Renders the receipt into a hidden print root and prints it (80 mm roll). The root is removed
 * when printing ends. The document is drawn exactly as the server gave it.
 */
export function printDoc(doc: ReceiptDoc): void {
  teardown();
  const host = document.createElement("div");
  host.id = ROOT_ID;
  host.setAttribute("aria-hidden", "true");
  host.innerHTML = renderToStaticMarkup(createElement(Receipt, { doc }));
  document.body.append(host);
  let timer: ReturnType<typeof setTimeout> | undefined;
  const done = () => {
    window.removeEventListener("afterprint", done);
    clearTimeout(timer);
    document.body.classList.remove(PRINTING_CLASS);
    host.remove();
    if (current === done) current = null;
  };
  window.addEventListener("afterprint", done);
  current = done;
  // If afterprint never fires (some browsers), the class and root still go away.
  timer = setTimeout(done, FALLBACK_MS);
  document.body.classList.add(PRINTING_CLASS);
  try {
    window.print();
  } catch (e) {
    done();
    throw e;
  }
}

/**
 * Prints the page itself under a scoped body class (for example "printing-zreport-a4"). The class
 * is on <body> only while printing and goes away on afterprint (or after a fallback timeout), so
 * the print rules written under it never touch another printout.
 */
export function printWithBodyClass(className: string): void {
  const done = () => {
    window.removeEventListener("afterprint", done);
    clearTimeout(timer);
    document.body.classList.remove(className);
  };
  const timer = setTimeout(done, FALLBACK_MS);
  window.addEventListener("afterprint", done);
  document.body.classList.add(className);
  try {
    window.print();
  } catch (e) {
    done();
    throw e;
  }
}
