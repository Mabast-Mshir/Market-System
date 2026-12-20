import { describe, expect, it } from "vitest";
import { localInputToIso } from "./datetime";

describe("localInputToIso", () => {
  it("returns null for an empty value", () => {
    expect(localInputToIso("")).toBeNull();
    expect(localInputToIso("garbage")).toBeNull();
  });

  it("keeps the typed wall-clock time and appends the browser's offset", () => {
    const iso = localInputToIso("2026-12-20T09:30")!;
    expect(iso).toMatch(/^2026-12-20T09:30:00[+-]\d{2}:\d{2}$/);
    // Round-trips to the same instant as the browser's own reading of the input.
    expect(new Date(iso).getTime()).toBe(new Date("2026-12-20T09:30").getTime());
  });
});
