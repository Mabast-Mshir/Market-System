import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { Receipt } from "./Receipt";
import type { ReceiptDoc } from "./checkoutApi";

const ROOT_ID = "receipt-print-root";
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
  const done = () => {
    window.removeEventListener("afterprint", done);
    host.remove();
    if (current === done) current = null;
  };
  window.addEventListener("afterprint", done);
  current = done;
  window.print();
}
