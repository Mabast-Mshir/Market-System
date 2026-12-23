import { describe, expect, it } from "vitest";
import { maskCode } from "./mask";

describe("maskCode", () => {
  it("shows four bullets and the last 4 characters, like the server's mask", () => {
    expect(maskCode("GIFTCARD0001")).toBe("•••• 0001");
    expect(maskCode("1234")).toBe("•••• 1234");
  });
});
