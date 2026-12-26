import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import { useScanQueue } from "./useScanQueue";

function deferred<T = void>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}
const flush = () => act(async () => { await Promise.resolve(); await Promise.resolve(); });

beforeEach(() => vi.useFakeTimers({ toFake: ["Date"] }));
afterEach(() => vi.useRealTimers());

function setup(send: (code: string) => Promise<unknown>, extra: Partial<Parameters<typeof useScanQueue>[0]> = {}) {
  const onFailure = vi.fn(async () => {});
  const onUnknownOutcome = vi.fn();
  const props = { send, onFailure, onUnknownOutcome, locked: false, ...extra };
  const view = renderHook((p: typeof props) => useScanQueue(p), { initialProps: props });
  return { ...view, onFailure, onUnknownOutcome, props };
}

describe("useScanQueue", () => {
  it("sends a burst strictly in order, one at a time", async () => {
    const gates: Array<ReturnType<typeof deferred<void>>> = [];
    const sent: string[] = [];
    let inflight = 0;
    let max = 0;
    const { result } = setup(async (code) => {
      sent.push(code);
      inflight += 1;
      max = Math.max(max, inflight);
      const g = deferred<void>();
      gates.push(g);
      await g.promise;
      inflight -= 1;
    });
    act(() => ["A", "B", "C", "D", "E"].forEach((c) => result.current.push(c)));
    await flush();
    expect(sent).toEqual(["A"]);
    expect(result.current.waiting).toBe(4);
    for (let i = 0; i < 5; i++) {
      gates[i].resolve();
      await flush();
    }
    expect(sent).toEqual(["A", "B", "C", "D", "E"]);
    expect(max).toBe(1);
    expect(result.current.waiting).toBe(0);
  });

  it("ignores empty input and the same code twice within 50 ms", async () => {
    const sent: string[] = [];
    const { result } = setup(async (c) => void sent.push(c));
    vi.setSystemTime(1_000);
    act(() => {
      result.current.push("   ");
      result.current.push("");
      result.current.push(" 123 ");
      result.current.push("123");
    });
    await flush();
    expect(sent).toEqual(["123"]);
    vi.setSystemTime(1_049);
    act(() => result.current.push("123"));
    await flush();
    expect(sent).toEqual(["123"]);
    vi.setSystemTime(1_100);
    act(() => result.current.push("123"));
    await flush();
    expect(sent).toEqual(["123", "123"]);
    act(() => result.current.push("456"));
    await flush();
    expect(sent).toEqual(["123", "123", "456"]);
  });

  it("pauses on an error prompt, keeps the rest, and resumes when the prompt closes", async () => {
    const sent: string[] = [];
    const prompt = deferred();
    const { result, onFailure } = setup(async (c) => {
      sent.push(c);
      if (c === "BAD") throw new ApiError(404, "unknown_barcode", "x", { code: "BAD" });
    }, {});
    onFailure.mockImplementation(() => prompt.promise);
    act(() => ["BAD", "B", "C"].forEach((c) => result.current.push(c)));
    await flush();
    expect(sent).toEqual(["BAD"]);
    expect(onFailure).toHaveBeenCalledWith("BAD", expect.objectContaining({ code: "unknown_barcode" }));
    expect(result.current.waiting).toBe(2);
    prompt.resolve();
    await flush();
    expect(sent).toEqual(["BAD", "B", "C"]);
    expect(result.current.waiting).toBe(0);
  });

  it("re-sends the scan that got a 401 after unlock, then continues", async () => {
    const sent: string[] = [];
    let first = true;
    const { result, rerender, props } = setup(async (c) => {
      sent.push(c);
      if (c === "A" && first) {
        first = false;
        throw new ApiError(401, "not_authenticated", "x");
      }
    });
    act(() => ["A", "B"].forEach((c) => result.current.push(c)));
    await flush();
    expect(sent).toEqual(["A"]);
    expect(result.current.waiting).toBe(2);
    rerender({ ...props, locked: true });
    await flush();
    expect(sent).toEqual(["A"]);
    rerender({ ...props, locked: false });
    await flush();
    expect(sent).toEqual(["A", "A", "B"]);
    expect(result.current.waiting).toBe(0);
  });

  it("does not send while locked", async () => {
    const sent: string[] = [];
    const { result, rerender, props } = setup(async (c) => void sent.push(c), { locked: true });
    act(() => result.current.push("A"));
    await flush();
    expect(sent).toEqual([]);
    rerender({ ...props, locked: false });
    await flush();
    expect(sent).toEqual(["A"]);
  });

  it("never re-sends after a network error, reports it and carries on", async () => {
    const sent: string[] = [];
    const { result, onUnknownOutcome } = setup(async (c) => {
      sent.push(c);
      if (c === "A") throw new ApiError(0, "network_error", "x");
    });
    act(() => ["A", "B"].forEach((c) => result.current.push(c)));
    await flush();
    expect(sent).toEqual(["A", "B"]);
    expect(onUnknownOutcome).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["500", new ApiError(500, "internal_error", "x")],
    ["502", new ApiError(502, "http_502", "x")],
    ["503", new ApiError(503, "http_503", "x")],
    ["504", new ApiError(504, "http_504", "x")],
    ["an unreadable 2xx body", new ApiError(200, "invalid_response", "x")],
  ])("treats %s as an unknown outcome: no re-send, no prompt", async (_n, error) => {
    const sent: string[] = [];
    const { result, onUnknownOutcome, onFailure } = setup(async (c) => {
      sent.push(c);
      if (c === "A") throw error;
    });
    act(() => ["A", "B"].forEach((c) => result.current.push(c)));
    await flush();
    expect(sent).toEqual(["A", "B"]);
    expect(onUnknownOutcome).toHaveBeenCalledWith("A");
    expect(onFailure).not.toHaveBeenCalled();
  });

  it("a 409 still opens a prompt", async () => {
    const { result, onFailure } = setup(async () => { throw new ApiError(409, "no_price", "x"); });
    act(() => result.current.push("A"));
    await flush();
    expect(onFailure).toHaveBeenCalledTimes(1);
  });
});
