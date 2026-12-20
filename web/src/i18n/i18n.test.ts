import { describe, expect, it } from "vitest";
import i18next from "i18next";
import { applyDocumentDirection, errorMessage, initI18n, isRtl, RTL_LANGUAGES } from "./index";

describe("direction", () => {
  it("knows RTL languages by language subtag", () => {
    expect(RTL_LANGUAGES).toContain("ckb");
    expect(isRtl("ar")).toBe(true);
    expect(isRtl("ckb-IQ")).toBe(true);
    expect(isRtl("AR_sa")).toBe(true);
    expect(isRtl("en-GB")).toBe(false);
  });

  it("sets lang and dir on <html>", () => {
    applyDocumentDirection("ar");
    expect(document.documentElement.dir).toBe("rtl");
    expect(document.documentElement.lang).toBe("ar");
    applyDocumentDirection("en-GB");
    expect(document.documentElement.dir).toBe("ltr");
    expect(document.documentElement.lang).toBe("en-GB");
  });
});

describe("initI18n", () => {
  it("loads Arabic and falls back to English for missing keys", async () => {
    await initI18n("ar");
    expect(i18next.t("login.title")).not.toBe("login.title");
    expect(i18next.t("login.title")).not.toBe(i18next.t("login.title", { lng: "en" }));
    await initI18n("xx");
    expect(i18next.t("login.title")).toBe(i18next.t("login.title", { lng: "en" }));
  });

  it("every Arabic key exists in English", async () => {
    const en = (await import("./locales/en.json")).default;
    const ar = (await import("./locales/ar.json")).default;
    const keys = (o: object, p = ""): string[] =>
      Object.entries(o).flatMap(([k, v]) => (typeof v === "object" ? keys(v, `${p}${k}.`) : [`${p}${k}`]));
    const enKeys = new Set(keys(en));
    expect(keys(ar).filter((k) => !enKeys.has(k))).toEqual([]);
    expect(keys(ar).length).toBeGreaterThan(10);
  });
});

describe("errorMessage", () => {
  it("prefers errors.<code>, then the server message", async () => {
    await initI18n("en");
    expect(errorMessage({ code: "invalid_credentials", message: "server text" })).toBe(
      i18next.t("errors.invalid_credentials"),
    );
    expect(errorMessage({ code: "something_new", message: "server text" })).toBe("server text");
  });
});
