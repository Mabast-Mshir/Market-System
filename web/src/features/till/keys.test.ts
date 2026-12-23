import { beforeAll, describe, expect, it } from "vitest";
import i18next from "i18next";
import { initI18n } from "../../i18n";
import { TILL_KEYS } from "./keys";

describe("TILL_KEYS", () => {
  beforeAll(() => initI18n("en"));
  it("matches the brief's table", () => {
    expect(TILL_KEYS.map((k) => [k.key, k.action])).toEqual([
      ["F1", "gift card"], ["F2", "search"], ["F3", "quantity"], ["F4", "void line"], ["F5", "customer"], ["F6", "price override"],
      ["F7", "suspend"], ["F8", "resume"], ["F9", "returns"], ["F10", "cash movement"],
      ["F11", "no-sale"], ["F12", "pay"], ["Escape", "cancel dialog"],
    ]);
  });
  it("has a translated label in English and Arabic for every key", async () => {
    for (const lng of ["en", "ar"]) {
      await i18next.changeLanguage(lng);
      for (const k of TILL_KEYS) expect(i18next.exists(k.labelKey), `${lng} ${k.labelKey}`).toBe(true);
    }
    await i18next.changeLanguage("en");
  });
});
