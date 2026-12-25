import { expect, it, vi } from "vitest";
import { ApiError } from "../api/client";
import { clearSessionKeys } from "../app/clearKeys";

vi.mock("../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../api/client";
import { lookUp } from "./knownCodes";

it("signing out forgets what codes meant", async () => {
  vi.mocked(apiFetch).mockResolvedValueOnce({ product_id: "p1" });
  await lookUp("mona s1", "60010018");
  vi.mocked(apiFetch).mockRejectedValue(new ApiError(0, "network_error", "x"));
  expect(await lookUp("mona s1", "60010018")).toMatchObject({ memory: true });
  await expect(lookUp("mona s2", "60010018")).rejects.toThrow(); // another store
  clearSessionKeys();
  await expect(lookUp("mona s1", "60010018")).rejects.toThrow();
});
