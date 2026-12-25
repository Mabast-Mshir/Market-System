import { afterEach, beforeEach, expect, it, vi } from "vitest";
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
  type("600100\n", 8);
  expect(scans).toEqual(["600100"]);
  expect([field("a").value, field("b").value]).toEqual(["05", ""]);
  expect(field("a")).toHaveFocus();
});

it("leaves what people type alone", () => {
  field("a").focus();
  type("1200\n", 90);
  expect(scans).toEqual([]);
  expect([field("a").value, submitted]).toEqual(["1200", 1]);
});

it("a quick number without Enter stays where it was typed", () => {
  field("a").focus();
  type("050327", 10);
  key("Enter", 400);
  expect(scans).toEqual([]);
  expect([field("a").value, submitted]).toEqual(["050327", 1]);
});

it("a typed digit before the scan is not part of the code", () => {
  field("a").focus();
  type("2", 200);
  key("6", 600);
  type("001234\n", 10);
  expect(scans).toEqual(["6001234"]);
  expect(field("a").value).toBe("2");
});

it("swallows the second Enter of a scanner that sends two, and nothing later", () => {
  field("a").focus();
  type("600100\n\n", 8);
  expect(submitted).toBe(0);
  key("Enter", 300);
  expect(submitted).toBe(1);
});

it("a key that is held down is no scan, nor is a shortcut", () => {
  field("a").focus();
  for (let i = 0; i < 6; i++) key("1", 30, { repeat: i > 0 });
  key("Enter", 30);
  expect(scans).toEqual([]);
});

it("takes a code with the uneven gaps of a Bluetooth scanner as one, and leaves no part of it", () => {
  field("a").value = "3";
  field("a").focus();
  const gaps = [300, 12, 85, 30, 100, 8, 60, 95, 10, 45, 99, 20, 70];
  [..."6001000000018"].forEach((c, i) => key(c, gaps[i]));
  key("Enter", 190);
  expect(scans).toEqual(["6001000000018"]);
  expect([field("a").value, submitted]).toEqual(["3", 0]);
});

it.each([[4, 80], [5, 60]])("%i characters at uneven gaps are typing, not half a code", (n) => {
  field("a").focus();
  "60123".slice(0, n).split("").forEach((c, i) => key(c, i === 2 ? 80 : 20));
  key("Enter", 20);
  expect(scans).toEqual([]);
  expect([field("a").value, submitted]).toEqual(["60123".slice(0, n), 1]);
});

it("a code that stalls in the middle is still one code", () => {
  field("a").value = "3";
  field("a").focus();
  type("600100", 15);
  key("0", 260);
  type("000018\n", 15);
  expect(scans).toEqual(["6001000000018"]);
  expect(field("a").value).toBe("3");
});

it("puts the page back to before the first key", () => {
  stop();
  const back: number[] = [];
  let n = 0;
  stop = listenForScans((code) => scans.push(code), { begin: () => { const at = ++n; return () => back.push(at); } });
  field("a").focus();
  key("2", 500); // typed
  key("6", 600);
  type("00100", 15);
  key("0", 260);
  type("000018\n", 15);
  expect([scans, back]).toEqual([["6001000000018"], [2]]);
});

it("leaves Enter in the scan box to the box, whatever the gaps", () => {
  stop();
  stop = listenForScans((code) => scans.push(code), { box: () => field("b") });
  field("b").focus();
  type("6001\n", 8);
  expect(scans).toEqual([]);
  expect([field("b").value, submitted]).toEqual(["6001", 1]);
});

it("ignores Shift in a code with capitals", () => {
  field("a").focus();
  for (const k of ["Shift", "A", "Shift", "B", "-", "1", "2", "Enter"]) key(k, 5);
  expect(scans).toEqual(["AB-12"]);
});
