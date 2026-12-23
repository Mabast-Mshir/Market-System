import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { ApiError } from "../../api/client";
import { initI18n } from "../../i18n";
import { product, renderAt } from "../products/testUtils";
import { MarkdownPage } from "./MarkdownPage";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

const CODE = "2900000000018";
const md = (over: Record<string, unknown> = {}) => ({
  id: "m1", product_id: "p1", unit_type: "each", quantity_grams: null, shelf_price_minor: 1250, original_minor: 1250,
  price_minor: 500, use_by: null, reason: "Short date", label_count: 2, created_by: "u1", created_at: "2026-12-22T10:00:00Z",
  cancelled_at: null, cancelled_by: null, sold: 0, voided: 0, unsold: 2, ...over,
});

type Call = [string, (RequestInit & { json?: any }) | undefined];
const posts = (path: string) => (mocked.mock.calls as Call[]).filter(([p, i]) => p === path && i?.method === "POST");
let print: ReturnType<typeof vi.fn>;
let found: Record<string, unknown>;
let createError: ApiError | null;
let list: ReturnType<typeof md>[];

beforeAll(() => initI18n("en"));
beforeEach(() => {
  found = product();
  createError = null;
  list = [];
  print = vi.fn();
  vi.stubGlobal("print", print);
  localStorage.clear();
  mocked.mockReset();
  mocked.mockImplementation(async (path: string, init?: { method?: string }) => {
    if (path.startsWith("/api/products?")) return { items: [found], next_cursor: null };
    if (path === "/api/products/p1") return found;
    if (path === "/api/markdowns" && init?.method === "POST") {
      if (createError) throw createError;
      return md();
    }
    if (path === "/api/markdowns") return { items: list, next_cursor: null };
    if (path === "/api/markdowns/m1/labels") {
      const labels = [{ code: CODE, name: { en: "Milk" }, original_minor: 1250, price_minor: 500, use_by: null, quantity_grams: null }];
      return { label_size: "40x30", labels };
    }
    if (path === "/api/markdowns/m1/cancel") return { voided: 2 };
    throw new Error(`unexpected ${path}`);
  });
});
afterEach(() => {
  window.dispatchEvent(new Event("afterprint"));
  vi.unstubAllGlobals();
});

const show = () => renderAt("/labels/markdowns", <Route path="/labels/markdowns" element={<MarkdownPage />} />, ["markdowns.create", "catalogue.view"]);

async function fill(price = "5.00") {
  await userEvent.type(screen.getByLabelText("Product"), "milk");
  await userEvent.click(await screen.findByRole("button", { name: /Milk/ }));
  await userEvent.type(screen.getByLabelText("Reduced price"), price);
  await userEvent.type(screen.getByLabelText("Reason"), "Short date");
  await userEvent.clear(screen.getByLabelText("Number of stickers"));
  await userEvent.type(screen.getByLabelText("Number of stickers"), "2");
}
const create = () => userEvent.click(screen.getByRole("button", { name: "Create and print" }));

describe("MarkdownPage", () => {
  it("creates the markdown and prints its stickers without keeping the codes", async () => {
    let printed = "";
    print.mockImplementation(() => {
      printed = document.getElementById("stickers-print-root")!.innerHTML;
      expect(document.body).toHaveClass("printing-stickers");
    });
    show();
    await fill();
    await create();
    await waitFor(() => expect(print).toHaveBeenCalled());
    expect(posts("/api/markdowns")[0][1]!.json).toEqual({
      product_id: "p1", price: "5.00", quantity_grams: null, use_by: null, reason: "Short date", label_count: 2,
    });
    expect(printed).toContain("sticker--40x30");
    expect(printed).toContain(CODE);
    expect(localStorage.length).toBe(0);
    expect(mocked.mock.calls.some(([p]) => p.includes(CODE))).toBe(false);
    expect(mocked.mock.calls.some(([p]) => p.startsWith("/api/settings"))).toBe(false);
    expect(await screen.findByRole("status")).toHaveTextContent("2");
  });

  it("asks a weighed product's weight in kilograms and sends grams", async () => {
    found = product({ unit_type: "weight" });
    show();
    await fill();
    await userEvent.type(screen.getByLabelText("Weight (kg)"), "1.25");
    await create();
    await waitFor(() => expect(posts("/api/markdowns")).toHaveLength(1));
    expect(posts("/api/markdowns")[0][1]!.json.quantity_grams).toBe(1250);
  });

  it("shows field errors and sends nothing for bad input", async () => {
    show();
    await fill("5.001");
    await create();
    expect(await screen.findByText(/Enter amounts like/)).toBeInTheDocument();
    expect(posts("/api/markdowns")).toHaveLength(0);
  });

  it("shows the server's refusal of a reduction over the limit", async () => {
    createError = new ApiError(403, "markdown_over_limit", "too large");
    show();
    await fill("0.01");
    await create();
    expect(await screen.findByRole("alert")).toHaveTextContent("needs permission to edit prices");
    expect(print).not.toHaveBeenCalled();
  });

  it("reprints and cancels a recent markdown", async () => {
    list = [md()];
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Print stickers for Milk" }));
    await waitFor(() => expect(print).toHaveBeenCalled());
    await userEvent.click(screen.getByRole("button", { name: "Cancel markdown for Milk" }));
    await userEvent.click(screen.getByRole("button", { name: "Cancel stickers" }));
    await waitFor(() => expect(posts("/api/markdowns/m1/cancel")).toHaveLength(1));
  });
});
