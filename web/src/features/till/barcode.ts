import JsBarcode from "jsbarcode";

/** A Code 128 barcode of `text` as SVG markup (bars only; the code is printed as text beside it). */
export function barcodeSvg(text: string, label: string): string {
  if (text === "") return "";
  try {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    JsBarcode(svg, text, { format: "CODE128", displayValue: false, width: 2, height: 48, margin: 0 });
    const w = svg.getAttribute("width");
    const h = svg.getAttribute("height");
    if (w && h) {
      svg.setAttribute("viewBox", `0 0 ${parseFloat(w)} ${parseFloat(h)}`);
      svg.removeAttribute("width");
      svg.removeAttribute("height");
    }
    svg.removeAttribute("style");
    svg.setAttribute("class", "receipt__barcode");
    svg.setAttribute("preserveAspectRatio", "xMidYMid meet");
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", label);
    return svg.outerHTML;
  } catch {
    return ""; // a code Code 128 cannot hold: the printed code is still on the slip
  }
}
