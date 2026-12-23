import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { ApiError, type ApiInit } from "../../api/client";
import { initI18n } from "../../i18n";
import { product, renderAt } from "../products/testUtils";
import { PromotionPreview } from "./PromotionPreview";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

const result = {
  at: "2099-01-01T00:00:00Z", is_member: true,
  lines: [{
    position: 1, product_id: "p1", sku: "MILK1", name: { en: "Milk" }, unit_type: "each", quantity: 3,
    unit_price_minor: 200, amount_minor: 600, discount_minor: 100, net_minor: 500, tax_rate_bp: 0, applications: [],
  }],
  applied: [{ promotion_id: "pr1", kind: "x_for_price", name: { en: "Milk deal" }, saving_minor: 100, line_positions: [1] }],
  subtotal_minor: 600, discount_minor: 100, amount_minor: 500, tax_minor: 25, total_minor: 525, tax_bands: [],
};

beforeAll(() => initI18n("en"));
beforeEach(() => {
  mocked.mockReset();
  mocked.mockImplementation(async (path: string) =>
    path.startsWith("/api/products?") ? { items: [product()], next_cursor: null } : result);
});

const show = () =>
  renderAt("/p", <Route path="/p" element={<PromotionPreview at="2099-01-01T00:00:00Z" />} />, ["catalogue.view"]);

async function addMilk(quantity: string) {
  await userEvent.type(screen.getByLabelText("Add a product to the preview"), "milk");
  await userEvent.click(await screen.findByRole("button", { name: /MILK1/ }));
  const input = screen.getByLabelText("Quantity of Milk");
  await userEvent.clear(input);
  await userEvent.type(input, quantity);
}

describe("PromotionPreview", () => {
  it("posts the lines and member toggle and renders savings and totals", async () => {
    show();
    await addMilk("3");
    await userEvent.click(screen.getByLabelText("As a member"));
    await userEvent.click(screen.getByRole("button", { name: "Calculate" }));
    expect(await screen.findByText("Milk deal")).toBeInTheDocument();
    expect(screen.getByText("You save").nextSibling).toHaveTextContent("$1.00");
    expect(screen.getByText("Total").nextSibling).toHaveTextContent("$5.25");
    expect(screen.getByText("Before promotions").nextSibling).toHaveTextContent("$6.00");
    const call = mocked.mock.calls.find(([p]) => p === "/api/promotions/preview")!;
    expect((call[1] as ApiInit).json).toEqual({
      lines: [{ product_id: "p1", quantity: 3 }], is_member: true, at: "2099-01-01T00:00:00Z",
    });
  });

  it("asks for a usable quantity instead of calling the server", async () => {
    show();
    await addMilk("1.5");
    await userEvent.click(screen.getByRole("button", { name: "Calculate" }));
    expect(screen.getByLabelText("Quantity of Milk")).toHaveAttribute("aria-invalid", "true");
    expect(mocked.mock.calls.some(([p]) => p === "/api/promotions/preview")).toBe(false);
  });

  it("shows the server's refusal", async () => {
    mocked.mockImplementation(async (path: string) => {
      if (path.startsWith("/api/products?")) return { items: [product()], next_cursor: null };
      throw new ApiError(409, "no_price", "The product has no price");
    });
    show();
    await addMilk("1");
    await userEvent.click(screen.getByRole("button", { name: "Calculate" }));
    await waitFor(() => expect(screen.getByRole("alert")).toBeInTheDocument());
  });
});
