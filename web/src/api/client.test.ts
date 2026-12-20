import { afterEach, describe, expect, it, vi } from "vitest";
import { errorMessage, initI18n } from "../i18n";
import { ApiError, apiFetch } from "./client";

function respond(body: BodyInit | null, init: ResponseInit) {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(body, init)));
}

afterEach(() => vi.unstubAllGlobals());

async function failure(call: Promise<unknown>): Promise<ApiError> {
  try {
    await call;
  } catch (e) {
    return e as ApiError;
  }
  throw new Error("expected apiFetch to reject");
}

describe("apiFetch", () => {
  it("turns a 409 error body into an ApiError", async () => {
    respond(JSON.stringify({ error: { code: "sku_taken", message: "SKU in use", details: { sku: "A1" } } }), {
      status: 409,
      headers: { "content-type": "application/json" },
    });
    const err = await failure(apiFetch("/api/catalogue/products"));
    expect(err).toBeInstanceOf(ApiError);
    expect(err.code).toBe("sku_taken");
    expect(err.status).toBe(409);
    expect(err.message).toBe("SKU in use");
    expect(err.details).toEqual({ sku: "A1" });
  });

  it("sends JSON bodies with same-origin credentials", async () => {
    respond("{}", { status: 200, headers: { "content-type": "application/json" } });
    await apiFetch("/api/auth/login", { method: "POST", json: { username: "a", password: "b" } });
    const [, init] = (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls[0];
    expect(init.credentials).toBe("same-origin");
    expect(init.body).toBe(JSON.stringify({ username: "a", password: "b" }));
    expect(new Headers(init.headers).get("content-type")).toBe("application/json");
  });

  it("returns undefined for a 204", async () => {
    respond(null, { status: 204 });
    await expect(apiFetch("/api/auth/logout", { method: "POST" })).resolves.toBeUndefined();
  });

  it("maps a non-JSON error page (proxy 502) to an ApiError, not a parse error", async () => {
    respond("<html>Bad Gateway</html>", { status: 502, headers: { "content-type": "text/html" } });
    const err = await failure(apiFetch("/api/x"));
    expect(err).toBeInstanceOf(ApiError);
    expect(err.code).toBe("http_502");
    expect(err.status).toBe(502);
  });

  it("maps Caddy's empty 413 to http_413 with translated text (en and ar)", async () => {
    respond("", { status: 413 });
    const err = await failure(apiFetch("/api/catalogue/import", { method: "POST" }));
    expect(err).toBeInstanceOf(ApiError);
    expect(err.code).toBe("http_413");
    await initI18n("en");
    expect(errorMessage(err)).toBe("That file is too large to upload");
    await initI18n("ar");
    expect(errorMessage(err)).toBe("الملف أكبر من أن يُرفع");
    await initI18n("en");
  });

  it("rejects a 2xx body that is not JSON with invalid_response", async () => {
    respond("<html>captive portal</html>", { status: 200, headers: { "content-type": "text/html" } });
    const err = await failure(apiFetch("/api/x"));
    expect(err.code).toBe("invalid_response");
    expect(err.status).toBe(200);
  });

  it("maps a network failure to network_error", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("Failed to fetch"))));
    const err = await failure(apiFetch("/api/x"));
    expect(err).toBeInstanceOf(ApiError);
    expect(err.code).toBe("network_error");
    expect(err.status).toBe(0);
  });

  it("keeps the 422 details list", async () => {
    const details = [{ loc: ["body", "name"], msg: "Field required", type: "missing" }];
    respond(JSON.stringify({ error: { code: "invalid_request", message: "Invalid request", details } }), { status: 422 });
    const err = await failure(apiFetch("/api/x"));
    expect(err.code).toBe("invalid_request");
    expect(err.details).toEqual(details);
  });

  it("does not set a content-type for FormData bodies", async () => {
    respond("{}", { status: 200 });
    const fd = new FormData();
    fd.append("file", new Blob(["a"]), "a.csv");
    await apiFetch("/api/catalogue/import", { method: "POST", body: fd });
    const [, init] = (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls[0];
    expect(new Headers(init.headers).has("content-type")).toBe(false);
  });
});
