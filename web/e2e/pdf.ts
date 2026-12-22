// A small reader for the PDFs Chromium writes (page.pdf): page sizes and the text drawn on
// them. Chromium writes plain (uncompressed) objects, FlateDecode content streams, and a
// ToUnicode CMap for every font, so the shown glyphs can be mapped back to text without a
// PDF library. It only needs to be good enough to tell a blank printout from a real one.
import { inflateSync } from "node:zlib";

export type PdfPage = { widthPt: number; heightPt: number };
/** `pageTexts[i]` is the text drawn on one page (in object order, which is enough to tell pages apart). */
export type PdfInfo = { pages: PdfPage[]; text: string; textOps: number; pageTexts: string[] };

type Obj = { dict: string; data: Buffer | null };

function objects(pdf: Buffer): Map<number, Obj> {
  const s = pdf.toString("latin1");
  const out = new Map<number, Obj>();
  for (const m of s.matchAll(/(\d+) 0 obj\b/g)) {
    const start = m.index! + m[0].length;
    const end = s.indexOf("endobj", start);
    if (end < 0) continue;
    const body = s.slice(start, end);
    const at = body.indexOf("stream");
    if (at < 0) {
      out.set(Number(m[1]), { dict: body, data: null });
      continue;
    }
    let from = start + at + "stream".length;
    if (s[from] === "\r") from++;
    if (s[from] === "\n") from++;
    const to = s.lastIndexOf("endstream", end);
    const raw = pdf.subarray(from, to);
    const dict = body.slice(0, at);
    let data: Buffer | null = raw;
    if (/\/FlateDecode/.test(dict)) {
      try {
        data = inflateSync(raw);
      } catch {
        data = null;
      }
    }
    out.set(Number(m[1]), { dict, data });
  }
  return out;
}

function utf16(hex: string): string {
  let r = "";
  for (let i = 0; i + 4 <= hex.length; i += 4) r += String.fromCharCode(parseInt(hex.slice(i, i + 4), 16));
  return r;
}

type CMap = { width: number; map: Map<string, string> };

/** code (hex, as shown) -> text, from a ToUnicode CMap; `width` is the code's hex length. */
function cmap(text: string): CMap {
  const map = new Map<string, string>();
  const space = /begincodespacerange\s*<([0-9A-Fa-f]+)>/.exec(text);
  for (const block of text.matchAll(/beginbfchar([\s\S]*?)endbfchar/g)) {
    for (const m of block[1].matchAll(/<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>/g)) map.set(m[1].toUpperCase(), utf16(m[2]));
  }
  for (const block of text.matchAll(/beginbfrange([\s\S]*?)endbfrange/g)) {
    for (const m of block[1].matchAll(/<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>/g)) {
      const lo = parseInt(m[1], 16);
      const hi = parseInt(m[2], 16);
      const first = parseInt(m[3], 16);
      for (let c = lo; c <= hi; c++) map.set(c.toString(16).toUpperCase().padStart(m[1].length, "0"), String.fromCharCode(first + c - lo));
    }
  }
  return { width: space ? space[1].length : 4, map };
}

/** The page sizes and the text of a PDF written by Chromium. */
export function readPdf(pdf: Buffer): PdfInfo {
  const objs = objects(pdf);
  // Font resource name (/F4) -> its ToUnicode map, through the font object it names.
  const fontMaps = new Map<string, CMap>();
  const unicodeOf = (fontObj: number) => {
    const ref = /\/ToUnicode\s+(\d+) 0 R/.exec(objs.get(fontObj)?.dict ?? "");
    const data = ref ? objs.get(Number(ref[1]))?.data : null;
    return data ? cmap(data.toString("latin1")) : null;
  };
  for (const { dict } of objs.values()) {
    for (const block of dict.matchAll(/\/Font\s*<<([^>]*)>>/g)) {
      for (const m of block[1].matchAll(/\/([\w.-]+)\s+(\d+) 0 R/g)) {
        const map = unicodeOf(Number(m[2]));
        if (map) fontMaps.set(m[1], map);
      }
    }
  }

  const pages: PdfPage[] = [];
  const pageTexts: string[] = [];
  let text = "";
  let textOps = 0;
  for (const { dict } of objs.values()) {
    if (!/\/Type\s*\/Page\b/.test(dict)) continue;
    const box = /\/MediaBox\s*\[\s*([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s*\]/.exec(dict);
    if (box) pages.push({ widthPt: Number(box[3]) - Number(box[1]), heightPt: Number(box[4]) - Number(box[2]) });
    const contents = /\/Contents\s+(\d+) 0 R/.exec(dict);
    const data = contents ? objs.get(Number(contents[1]))?.data : null;
    if (!data) continue;
    const from = text.length;
    let font: CMap | undefined;
    let actual: string | null = null; // inside /Span <</ActualText ...>> BDC ... EMC
    const ops =
      /\/([\w.-]+)\s+[-\d.]+\s+Tf|(\[(?:[^\]\\]|\\.)*\]|<[0-9A-Fa-f]*>)\s*(?:TJ|Tj)|\/ActualText\s*(\((?:[^)\\]|\\.)*\)|<[0-9A-Fa-f]*>)\s*>>\s*BDC|\b(EMC|ET|T\*)\b/g;
    for (const m of data.toString("latin1").matchAll(ops)) {
      if (m[1]) font = fontMaps.get(m[1]);
      else if (m[2]) {
        textOps++;
        if (actual !== null) continue; // the span's ActualText stands for these glyphs
        for (const h of m[2].matchAll(/<([0-9A-Fa-f]*)>/g)) {
          const w = font?.width ?? 4;
          for (let i = 0; i + w <= h[1].length; i += w) text += font?.map.get(h[1].slice(i, i + w).toUpperCase()) ?? "";
        }
      } else if (m[3]) {
        actual = m[3].startsWith("(") ? m[3].slice(1, -1).replace(/\\(.)/g, "$1") : utf16(m[3].slice(1, -1).replace(/^FEFF/i, ""));
        text += actual;
      } else if (m[4] === "EMC") actual = null;
      else text += " ";
    }
    text += "\n";
    pageTexts.push(text.slice(from).replace(/[ \t]+/g, " "));
  }
  return { pages, text: text.replace(/[ \t]+/g, " "), textOps, pageTexts };
}

export const MM_PT = 72 / 25.4;
