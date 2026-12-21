import { beforeAll, describe, expect, it } from "vitest";
import { ApiError } from "../api/client";
import { initI18n } from "../i18n";
import { apiErrorText } from "./errors";

beforeAll(() => initI18n("en"));

describe("apiErrorText", () => {
  it("translates a known code, including the reserved till code", () => {
    expect(apiErrorText(new ApiError(422, "till_code_reserved", "x"))).toBe(
      "The code M is reserved for manual sales. Choose another till code.",
    );
  });
  it("uses the generic validation message for an unknown 422 code", () => {
    expect(apiErrorText(new ApiError(422, "brand_new", "Developer text"))).toBe("Some of the values are not valid");
  });
  it("keeps the server message for other unknown codes, and a generic one for non-API errors", () => {
    expect(apiErrorText(new ApiError(409, "brand_new", "Server text"))).toBe("Server text");
    expect(apiErrorText(new Error("boom"))).toBe("Something went wrong on the server");
  });
});
