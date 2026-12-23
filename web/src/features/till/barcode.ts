import JsBarcode from "jsbarcode";

/** EAN-13, EAN-8 and UPC-A codes are drawn as such; anything else (GTIN-14, shop codes) as Code 128. */
export function retailFormat(code: string): "EAN13" | "EAN8" | "UPC" | "CODE128" {
  const formats = { 13: "EAN13", 8: "EAN8", 12: "UPC" } as const;
  return (/^[0-9]+$/.test(code) && formats[code.length as 13 | 8 | 12]) || "CODE128";
}

/** A barcode of `text` as SVG markup (bars only; the code is printed as text beside it). */
export function barcodeSvg(
  text: string,
  label: string,
  { format = "CODE128", className = "receipt__barcode", stretch = false }: {
    format?: string;
    className?: string;
    /** Fill the CSS box: the width (and so the bar width scanners need) holds, only the height shrinks. */
    stretch?: boolean;
  } = {},
): string {
  if (text === "") return "";
  try {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    JsBarcode(svg, text, { format, displayValue: false, width: 2, height: 48, margin: 0 });
    const w = svg.getAttribute("width");
    const h = svg.getAttribute("height");
    if (w && h) {
      svg.setAttribute("viewBox", `0 0 ${parseFloat(w)} ${parseFloat(h)}`);
      svg.removeAttribute("width");
      svg.removeAttribute("height");
    }
    svg.removeAttribute("style");
    svg.setAttribute("class", className);
    svg.setAttribute("preserveAspectRatio", stretch ? "none" : "xMidYMid meet");
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", label);
    return svg.outerHTML;
  } catch {
    return ""; // a code the format cannot hold: the printed code is still on the slip
  }
}
