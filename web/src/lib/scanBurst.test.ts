import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { listenForScans } from "./scanBurst";

let at = 0;
let stop: () => void;
let scans: string[];
let submitted: number;

/** What a browser does with a key: the event, and if nobody objects the character. */
function key(k: string, gap: number, init: KeyboardEventInit = {}) {
  at += gap;
  const el = document.activeElement as HTMLInputElement;
  const e = new KeyboardEvent("keydown", { key: k, bubbles: true, cancelable: true, ...init });
  Object.defineProperty(e, "timeStamp", { value: at });
  if (!el.dispatchEvent(e)) return;
  if (k === "Enter") return void (el.closest("form") && (submitted += 1));
  if (k.length !== 1 || !(el instanceof HTMLInputElement)) return;
  el.value += k;
  el.dispatchEvent(new Event("input", { bubbles: true }));
}
const type = (text: string, gap: number) => [...text].forEach((c) => key(c === "\n" ? "Enter" : c, gap));
const field = (id: string) => document.getElementById(id) as HTMLInputElement;

beforeEach(() => {
  document.body.innerHTML = '<form><input id="a"><input id="b"></form><button id="c">x</button>';
  at = 1000;
  scans = [];
  submitted = 0;
  stop = listenForScans((code) => scans.push(code));
});
afterEach(() => stop());

it("takes a burst that ends in Enter as a scan, wherever it lands, and puts the field back", () => {
  field("a").value = "3";
  field("a").focus();
  const heard = vi.fn();
  field("a").addEventListener("input", heard);
  type("6001000000018\n", 8);
  expect(scans).toEqual(["6001000000018"]);
  expect(field("a").value).toBe("3");
  expect(heard.mock.calls.length).toBeGreaterThan(13); // the page heard of the restored value too
  expect(submitted).toBe(0);
  expect(field("a")).toHaveFocus();
});

it("puts every field back when the focus moved on during the burst", () => {
  field("a").value = "05";
  field("a").addEventListener("input", () => field("a").value.length === 4 && field("b").focus());
  field("a").focus();
  type("60010018\n", 8);
  expect(scans).toEqual(["60010018"]);
  expect([field("a").value, field("b").value]).toEqual(["05", ""]);
  expect(field("a")).toHaveFocus();
});

/** Keys with these pauses before them, then Enter. */
const keys = (text: string, gaps: number[], enter: number) => {
  [...text].forEach((c, i) => key(c, i === 0 ? 1000 : gaps[(i - 1) % gaps.length]));
  key("Enter", enter);
};
const EAN = "6001000000018";
/** The whole code at speed, so long after what came before. */
const keys2 = (text: string, pause: number) => {
  key(text[0], pause);
  type(`${text.slice(1)}\n`, 15);
};

it.each([
  ["even", [8], 10],
  ["uneven, as over Bluetooth", [12, 85, 30, 100, 8, 60, 95, 10, 45, 99, 20, 70], 190],
  ["with one stall", [15, 15, 15, 15, 400, 15, 15, 15, 15, 15, 15, 15], 20],
])("a real code, %s, is a scan and leaves nothing in the field", (_, gaps, enter) => {
  field("a").value = "3";
  field("a").focus();
  keys(EAN, gaps, enter);
  expect(scans).toEqual([EAN]);
  expect([field("a").value, submitted]).toEqual(["3", 0]);
});

it.each([
  ["yoghurt", [90, 210, 120, 95, 180, 100], 150],
  ["Leaking", [40, 45, 30, 50, 35, 40], 60],
  ["the lid of the box is off", [130, 20, 25, 140, 160], 180],
  ["AB-1234567", [8], 8],
  ["12 34567890", [20], 20],
  ["1200", [8], 8],
  ["1234567", [8], 8],
  ["05032027", [200, 300, 250], 200],
  ["60010018", [15], 260],
  ["6001000000018", [15, 300, 15, 15, 400, 15], 20],
  ["6001000000018", [15, 15, 600, 15, 15, 15, 15, 15, 15, 15, 15, 15], 260],
])("%s typed with gaps of %j is typing", (text, gaps, enter) => {
  field("a").focus();
  keys(text, gaps, enter);
  expect(scans).toEqual([]);
  expect([field("a").value, submitted]).toEqual([text, 1]);
});

it("a number typed just before the scan stays", () => {
  field("a").focus();
  key("1", 1000);
  key("2", 150);
  keys2(EAN, 300);
  expect(scans).toEqual([EAN]);
  expect(field("a").value).toBe("12");
});

it("typing, then a click, then a scan: the scan takes back only itself", () => {
  field("a").focus();
  type("Leaking 12", 90);
  field("b").dispatchEvent(new Event("pointerdown", { bubbles: true }));
  field("b").focus();
  key("6", 120);
  type(`${EAN.slice(1)}\n`, 15);
  expect(scans).toEqual([EAN]);
  expect([field("a").value, field("b").value]).toEqual(["Leaking 12", ""]);
});

it.each(["Backspace", "ArrowLeft", "Tab"])("%s ends a run", (k) => {
  field("a").focus();
  type("6001", 15);
  key(k, 15);
  type("0018\n", 15);
  expect(scans).toEqual([]);
});

describe("in the date fields", () => {
  beforeEach(() => document.querySelector("form")!.setAttribute("data-date-field", ""));
  it.each([
    ["05032027", 60, false], // the 5th of March, typed fast
    ["05032027", 20, true], // nobody types like that
    ["99887766", 60, true], // no date
    [EAN, 60, true],
  ])("%s at %i ms: a scan is %s", (text, gap, isScan) => {
    field("a").focus();
    keys(text, [gap], 100);
    expect(scans).toEqual(isScan ? [text] : []);
    expect(field("a").value).toBe(isScan ? "" : text);
  });
});

it("swallows the second Enter of a scanner that sends two, and nothing later", () => {
  field("a").focus();
  type("60010018\n\n", 8);
  expect(submitted).toBe(0);
  key("Enter", 300);
  expect(submitted).toBe(1);
});

it("a key that is held down is no scan", () => {
  field("a").focus();
  for (let i = 0; i < 12; i++) key("1", 30, { repeat: i > 0 });
  key("Enter", 30);
  expect(scans).toEqual([]);
});

it("puts the page back to before the first key", () => {
  stop();
  const back: number[] = [];
  let n = 0;
  stop = listenForScans((code) => scans.push(code), { begin: () => { const at = ++n; return () => back.push(at); } });
  field("a").focus();
  key("2", 500); // typed
  keys(EAN, [15, 15, 15, 15, 260, 15, 15, 15, 15, 15, 15, 15], 15);
  expect([scans, back]).toEqual([[EAN], [2]]);
});

it("leaves Enter in the scan box to the box, whatever the text and the gaps", () => {
  stop();
  stop = listenForScans((code) => scans.push(code), { box: () => field("b") });
  field("b").focus();
  type("AB-60010018\n", 8);
  expect(scans).toEqual([]);
  expect([field("b").value, submitted]).toEqual(["AB-60010018", 1]);
});
