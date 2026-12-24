import { expect, it } from "vitest";
import { renderHook } from "@testing-library/react";
import { ApiError, ApprovalCancelled } from "../api/client";
import { isUnknownOutcome } from "./outcome";
import { requestKeys, useFormKeys } from "./requestKeys";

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

it("a form retries under the key it sent with, though another form's answer settled it", () => {
  const keys = requestKeys();
  const old = renderHook(() => useFormKeys(keys));
  const now = renderHook(() => useFormKeys(keys));
  const key = old.result.current.send("a");
  expect(now.result.current.send("a")).toBe(key);
  now.result.current.unanswered("a");
  old.result.current.recorded("a");
  expect(now.result.current.send("a")).toBe(key);
  now.result.current.refused("a"); // signed out, say
  expect(now.result.current.send("a")).toBe(key);
  now.result.current.recorded("a");
  expect(now.result.current.send("a")).not.toBe(key);
});

it("a request recorded while another form still sends it keeps its key until that one is answered", () => {
  const keys = requestKeys();
  const old = renderHook(() => useFormKeys(keys)).result.current;
  const now = renderHook(() => useFormKeys(keys)).result.current;
  const key = old.send("a");
  now.send("a");
  old.recorded("a");
  now.refused("a");
  expect(now.send("a")).toBe(key);
});

it("an answer after the form was closed was seen by nobody, so the key stays", () => {
  const keys = requestKeys();
  const old = renderHook(() => useFormKeys(keys));
  const key = old.result.current.send("a");
  old.unmount();
  old.result.current.recorded("a");
  keys.clear({ keepUnknown: true });
  expect(renderHook(() => useFormKeys(keys)).result.current.send("a")).toBe(key);
});

it("every 5xx, no answer and an unreadable one leave the outcome unknown", () => {
  for (const status of [0, 500, 502, 503, 504]) expect(isUnknownOutcome(new ApiError(status, "x", "x"))).toBe(true);
  expect(isUnknownOutcome(new ApiError(200, "invalid_response", "x"))).toBe(true);
  expect(isUnknownOutcome(new ApprovalCancelled(true))).toBe(true);
  for (const e of [new ApiError(401, "x", "x"), new ApiError(409, "x", "x"), new ApprovalCancelled(), new Error("x")]) {
    expect(isUnknownOutcome(e)).toBe(false);
  }
});
