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

describe("document direction follows the resolved UI language", () => {
  it("is rtl/ar for Arabic", async () => {
    await initI18n("ar-IQ");
    expect(document.documentElement.dir).toBe("rtl");
    expect(document.documentElement.lang).toBe("ar");
  });
  it("is ltr/en for an RTL locale with no translation (ckb, fa)", async () => {
    for (const l of ["ckb", "fa-IR"]) {
      await initI18n(l);
      expect(document.documentElement.dir).toBe("ltr");
      expect(document.documentElement.lang).toBe("en");
    }
  });
});

describe("error codes", () => {
  it("every code the API can raise has en and ar text", async () => {
    const { API_ERROR_CODES } = await import("./errorCodes");
    const en = (await import("./locales/en.json")).default.errors as Record<string, string>;
    const ar = (await import("./locales/ar.json")).default.errors as Record<string, string>;
    const missing = API_ERROR_CODES.filter((c) => !en[c] || !ar[c]);
    expect(missing).toEqual([]);
  });

  it("every API error code has en and ar text", async () => {
    const en = (await import("./locales/en.json")).default.errors as Record<string, string>;
    const ar = (await import("./locales/ar.json")).default.errors as Record<string, string>;
    const codes = ["not_found", "conflict", "validation_failed", "forbidden", "not_authenticated", "file_too_large",
      "invalid_request", "method_not_allowed", "internal_error", "invalid_credentials", "network_error",
      "invalid_response", "http_413", "http_502", "http_503",
      "sku_taken", "invalid_sku", "invalid_text", "invalid_locale", "missing_default_locale_name", "unknown_tax_class",
      "unknown_category", "unit_type_locked", "invalid_barcode", "barcode_taken", "invalid_amount", "effective_in_past",
      "invalid_period", "already_cancelled", "price_already_effective", "store_required", "no_store",
      "invalid_cursor", "invalid_limit", "invalid_search", "invalid_category",
      "import_invalid", "encoding", "reason_required", "invalid_reason", "invalid_delta", "not_adjustable",
      "username_taken", "invalid_username", "unknown_role", "user_not_found", "cannot_deactivate_self", "last_admin",
      "unknown_permission", "role_not_found", "admin_role_protected", "weak_password",
      "role_not_assignable",
      "till_code_invalid", "till_code_reserved", "till_code_taken", "not_a_till", "tender_code_invalid",
      "tender_code_duplicate", "tender_kind_invalid", "tender_cash_invalid", "tax_rounding_invalid",
      "cash_rounding_invalid", "denominations_invalid", "refund_limit_invalid", "price_override_invalid",
      "idle_lock_invalid", "receipt_header_invalid", "layout_invalid", "layout_overlap", "pin_invalid",
      // import row codes
      "invalid_price", "required", "required_for_new", "duplicate_sku", "duplicate_barcode", "unknown_column",
      "duplicate_column", "missing_column", "invalid_value", "category_too_deep", "forbidden_price_change",
      "column_count", "too_many_rows", "malformed_csv", "empty_file", "no_rows"];
    for (const c of codes) {
      expect(en[c], c).toBeTruthy();
      expect(ar[c], c).toBeTruthy();
    }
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
    // Plural forms differ per language (_one/_other in English, six forms in Arabic): compare
    // them by base key, and everything else exactly.
    const base = (k: string) => k.replace(/_(zero|one|two|few|many|other)$/, "");
    const enKeys = new Set(keys(en).map(base));
    const arKeys = new Set(keys(ar).map(base));
    expect(keys(ar).map(base).filter((k) => !enKeys.has(k))).toEqual([]);
    expect([...enKeys].filter((k) => !arKeys.has(k))).toEqual([]); // nothing untranslated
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
