import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { ApiError } from "../../api/client";
import { initI18n } from "../../i18n";
import { product, renderAt } from "../products/testUtils";
import { expiring } from "../stock/testData";
import { clearSessionKeys } from "../../app/clearKeys";
import { keepUnsavedWork } from "../../lib/unsavedWork";
import { markdownKeys } from "./markdownKeys";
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
let replayedAt: string | null;
let unsold: number | null;
let list: ReturnType<typeof md>[];

beforeAll(() => initI18n("en"));
beforeEach(() => {
  found = product();
  createError = null;
  replayedAt = null;
  unsold = null;
  list = [];
  print = vi.fn();
  vi.stubGlobal("print", print);
  localStorage.clear();
  mocked.mockReset();
  mocked.mockImplementation(async (path: string, init?: { method?: string }) => {
    if (path === "/api/products/search") return { items: [found], next_cursor: null };
    if (path === "/api/products/p1") return found;
    if (path === "/api/markdowns" && init?.method === "POST") {
      if (createError) throw createError;
      return { ...md(), replayed_at: replayedAt, ...(unsold === null ? {} : { unsold }) };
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
  markdownKeys.clear();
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
      idempotency_key: expect.stringMatching(/^[0-9a-f-]{36}$/),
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

  it("takes Arabic digits in the price, the weight and the number", async () => {
    found = product({ unit_type: "weight" });
    show();
    await fill("٥٫٢٥");
    await userEvent.type(screen.getByLabelText("Weight (kg)"), "١٫٢٥");
    await userEvent.clear(screen.getByLabelText("Number of stickers"));
    await userEvent.type(screen.getByLabelText("Number of stickers"), "٣");
    await create();
    await waitFor(() => expect(posts("/api/markdowns")).toHaveLength(1));
    expect(posts("/api/markdowns")[0][1]!.json).toMatchObject({ price: "5.25", quantity_grams: 1250, label_count: 3 });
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

describe("stickers for a batch of the expiry list", () => {
  async function open(batch = expiring()) {
    const view = renderAt("/", <><Route path="/" element={<p />} /><Route path="/labels/markdowns" element={<MarkdownPage />} /></>, ["markdowns.create", "catalogue.view"]);
    await act(() => view.router.navigate("/labels/markdowns", { state: { batch } }));
    return view;
  }

  it("has the product, the date and all that is left filled in", async () => {
    await open();
    expect(await screen.findByText("Current price: $12.50 each")).toBeInTheDocument();
    expect(screen.queryByLabelText(/Use by/)).toBeNull();
    expect(screen.getByText("26/12/2026")).toBeInTheDocument();
    const count = screen.getByLabelText("Number of stickers");
    expect(count).toHaveValue("8");
    await userEvent.type(screen.getByLabelText("Reduced price"), "5");
    await userEvent.clear(count);
    await userEvent.type(count, "9");
    await create();
    expect(count).toHaveAccessibleDescription("At most 8 stickers");
    expect(posts("/api/markdowns")).toEqual([]);
    await userEvent.clear(count);
    await userEvent.type(count, "6");
    await create();
    await waitFor(() => expect(print).toHaveBeenCalled());
    expect(posts("/api/markdowns")[0][1]!.json).toEqual({
      product_id: "p1", batch_id: "b1", price: "5", quantity_grams: null, reason: "Short date", label_count: 6,
      idempotency_key: expect.stringMatching(/^[0-9a-f-]{36}$/),
    });
    expect(screen.getByRole("link", { name: "Back to the expiry dates" })).toHaveAttribute("href", "/stock/expiry");
    expect(screen.getByLabelText("Product")).toBeInTheDocument(); // the next ones are chosen by hand
  });

  it("prints when the answer comes late, but does not take the user back from another page", async () => {
    const view = await open();
    await userEvent.type(await screen.findByLabelText("Reduced price"), "5");
    await screen.findByText(/Current price/);
    let answer = () => {};
    const usual = mocked.getMockImplementation()!;
    mocked.mockImplementation(async (path, init) => {
      if (path === "/api/markdowns" && init?.method === "POST") await new Promise<void>((r) => (answer = r));
      return usual(path, init);
    });
    await create();
    await act(() => view.router.navigate("/"));
    await act(async () => answer());
    await waitFor(() => expect(print).toHaveBeenCalled());
    expect(view.router.state.location.pathname).toBe("/");
  });

  it("asks the weight of each for weighed goods, and says how many that makes", async () => {
    found = product({ unit_type: "weight" });
    await open(expiring({ unit_type: "weight", quantity_remaining: 1500 }));
    await userEvent.type(await screen.findByLabelText("Weight (kg)"), "0.4");
    expect(screen.getByLabelText("Number of stickers")).toHaveAccessibleDescription("At most 3 stickers");
    await userEvent.type(screen.getByLabelText("Reduced price"), "5");
    await create();
    await waitFor(() => expect(posts("/api/markdowns")[0][1]!.json).toMatchObject({ quantity_grams: 400, label_count: 1 }));
  });

  it("explains that some already have stickers", async () => {
    createError = new ApiError(409, "batch_short", "x", { batch_id: "b1", remaining: 8, on_stickers: 5 });
    await open();
    await userEvent.type(await screen.findByLabelText("Reduced price"), "5");
    await screen.findByText(/Current price/);
    await create();
    expect(await screen.findByRole("alert")).toHaveTextContent("5 of 8 already have stickers. Still without a sticker: 3.");
    expect(screen.getByLabelText("Number of stickers")).toHaveValue("3");
  });

  it("says so when all have stickers, and can be tried again once some were cancelled", async () => {
    createError = new ApiError(409, "batch_short", "x", { batch_id: "b1", remaining: 6, on_stickers: 6 });
    await open();
    await userEvent.type(await screen.findByLabelText("Reduced price"), "5");
    await screen.findByText(/Current price/);
    const count = screen.getByLabelText("Number of stickers");
    await create();
    await waitFor(() => expect(count).toHaveValue("6")); // of the eight there were, two are sold
    await userEvent.clear(count);
    await userEvent.type(count, "2");
    await create();
    expect(await screen.findByRole("alert")).toHaveTextContent("All 6 already have stickers.");
    expect(document.body).not.toHaveTextContent(/At most|not enough/);
    createError = null;
    await create();
    await waitFor(() => expect(print).toHaveBeenCalled());
    expect(posts("/api/markdowns").map(([, i]) => i!.json.label_count)).toEqual([8, 2, 2]);
  });

  it("goods past their date can only be thrown away", async () => {
    createError = new ApiError(422, "already_expired", "x");
    await open();
    await userEvent.type(await screen.findByLabelText("Reduced price"), "5");
    await screen.findByText(/Current price/);
    await create();
    expect(await screen.findByRole("alert")).toHaveTextContent("past their date. Throw them away");
  });

  it("without an answer exactly the same is sent again, also after signing in again", async () => {
    createError = new ApiError(0, "network_error", "x");
    const view = await open();
    await userEvent.type(await screen.findByLabelText("Reduced price"), "5");
    await screen.findByText(/Current price/);
    await create();
    expect(await screen.findByRole("alert")).toHaveTextContent("they are not made twice");
    for (const label of ["Reduced price", "Reason", "Number of stickers"]) expect(screen.getByLabelText(label)).toBeDisabled();
    keepUnsavedWork();
    view.unmount();
    clearSessionKeys();
    createError = null;
    replayedAt = "2026-12-25T08:00:00Z";
    await open();
    expect(await screen.findByLabelText("Reduced price")).toHaveValue("5");
    await screen.findByText(/Current price/);
    await userEvent.click(screen.getByRole("button", { name: "Send again" }));
    expect(await screen.findByText(/Created 2 stickers\. Already recorded at Dec 25, 2026/)).toBeInTheDocument();
    await waitFor(() => expect(print).toHaveBeenCalled()); // nobody has them on paper yet
    const [first, second] = posts("/api/markdowns").map(([, i]) => i!.json);
    expect(second).toEqual(first);
  });

  it("after a repeat prints only what is still unsold, and says how many", async () => {
    replayedAt = "2026-12-25T08:00:00Z";
    unsold = 1;
    show();
    await fill();
    await create();
    expect(await screen.findByText(/Already recorded at Dec 25, 2026.*1 is still unsold\./)).toBeInTheDocument();
    await waitFor(() => expect(print).toHaveBeenCalledTimes(1));
    unsold = 0;
    await fill();
    await create();
    expect(await screen.findByText(/None is unsold any more, so nothing is printed\./)).toBeInTheDocument();
    expect(posts("/api/markdowns/m1/labels")).toHaveLength(1);
  });
});
