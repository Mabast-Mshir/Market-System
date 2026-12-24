import { expect, it } from "vitest";
import { requestKeys } from "./requestKeys";

it("gives a new key once the request was recorded or refused", () => {
  const keys = requestKeys();
  const first = keys.send("a");
  expect(keys.send("b")).not.toBe(first);
  keys.recorded("a");
  const second = keys.send("a");
  expect(second).not.toBe(first);
  keys.refused("a");
  expect(keys.send("a")).not.toBe(second);
});

it("keeps the key of an unanswered request through refusals, until it is recorded", () => {
  const keys = requestKeys();
  const key = keys.send("a");
  keys.unanswered("a");
  for (let i = 0; i < 2; i++) {
    expect(keys.send("a")).toBe(key);
    keys.refused("a");
  }
  expect(keys.send("a")).toBe(key);
  keys.recorded("a");
  expect(keys.send("a")).not.toBe(key);
});

it("keeps the key while the same request is still being sent elsewhere", () => {
  const keys = requestKeys();
  const key = keys.send("a");
  expect(keys.send("a")).toBe(key);
  keys.refused("a");
  expect(keys.send("a")).toBe(key);
});

it("knows which requests may have been recorded", () => {
  const keys = requestKeys();
  expect(keys.isUnknown("a")).toBe(false);
  keys.send("a");
  expect(keys.isUnknown("a")).toBe(true);
  keys.refused("a");
  expect(keys.isUnknown("a")).toBe(false);
  keys.send("a");
  keys.unanswered("a");
  expect(keys.isUnknown("a")).toBe(true);
  keys.send("b"); // another request does not push it out
  expect(keys.isUnknown("a")).toBe(true);
});

it("settling a forgotten request does nothing", () => {
  const keys = requestKeys();
  keys.send("a");
  keys.clear();
  keys.unanswered("a");
  keys.refused("a");
  keys.recorded("a");
  expect(keys.send("a")).toEqual(expect.any(String));
});
