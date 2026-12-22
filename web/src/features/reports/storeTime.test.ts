import { describe, expect, it } from "vitest";
import { businessDayAt, storeLocalToIso } from "./storeTime";

describe("storeTime", () => {
  it("uses the store's offset for that date, DST-correct", () => {
    expect(storeLocalToIso("2026-12-20T09:30", "Asia/Baghdad")).toBe("2026-12-20T09:30:00+03:00");
    expect(storeLocalToIso("2026-01-15T09:30", "Europe/London")).toBe("2026-01-15T09:30:00+00:00");
    expect(storeLocalToIso("2026-07-15T09:30", "Europe/London")).toBe("2026-07-15T09:30:00+01:00");
    expect(storeLocalToIso("2026-03-29T12:00", "Europe/London")).toBe("2026-03-29T12:00:00+01:00");
    expect(storeLocalToIso("2026-07-15T09:30", "America/New_York")).toBe("2026-07-15T09:30:00-04:00");
    expect(storeLocalToIso("", "UTC")).toBeNull();
    expect(storeLocalToIso("2026-02-31T10:00", "UTC")).toBeNull();
  });
  it("the business day is the day before until the cut-off", () => {
    const at = new Date("2026-12-20T01:30:00Z"); // 04:30 in Baghdad
    expect(businessDayAt(at, "Asia/Baghdad", "04:00")).toBe("2026-12-20");
    expect(businessDayAt(at, "Asia/Baghdad", "05:00")).toBe("2026-12-19");
  });
});
