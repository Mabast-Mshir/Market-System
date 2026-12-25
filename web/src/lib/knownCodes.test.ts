import { expect, it, vi } from "vitest";
import { ApiError } from "../api/client";
import { clearSessionKeys } from "../app/clearKeys";

vi.mock("../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../api/client";
import { lookUp, recheck } from "./knownCodes";

it("signing out forgets what codes meant", async () => {
  vi.mocked(apiFetch).mockResolvedValueOnce({ product_id: "p1" });
  await lookUp("mona s1", "60010018");
  vi.mocked(apiFetch).mockRejectedValue(new ApiError(0, "network_error", "x"));
  expect(await lookUp("mona s1", "60010018")).toMatchObject({ memory: true });
  await expect(lookUp("mona s2", "60010018")).rejects.toThrow(); // another store
  clearSessionKeys();
  await expect(lookUp("mona s1", "60010018")).rejects.toThrow();
});

it("a code that is asked about again is remembered as the server says now", async () => {
  const milk = { product_id: "p1", name: { en: "Milk" }, unit_type: "each", quantity: 24, source: "case" };
  const was = { code: "16001018", product_id: "p1", source: "case", quantity: 24 };
  const offline = new ApiError(0, "network_error", "x");
  vi.mocked(apiFetch).mockReset();
  vi.mocked(apiFetch).mockResolvedValueOnce(milk);
  await lookUp("mona s1", was.code);
  vi.mocked(apiFetch).mockResolvedValueOnce({ ...milk, quantity: 12 });
  expect(await recheck(was)).toMatchObject({ now: { quantity: 12 } });
  vi.mocked(apiFetch).mockRejectedValueOnce(offline);
  expect(await lookUp("mona s1", was.code)).toMatchObject({ memory: true, scan: { quantity: 12 } });
  vi.mocked(apiFetch).mockRejectedValueOnce(new ApiError(404, "unknown_barcode", "x"));
  expect(await recheck(was)).toEqual({ now: null });
  vi.mocked(apiFetch).mockRejectedValueOnce(offline);
  await expect(lookUp("mona s1", was.code)).rejects.toThrow();
});
