import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { ApiError } from "../../api/client";
import { initI18n } from "../../i18n";
import { renderAt } from "../products/testUtils";
import { GiftCardBatchesPage } from "./GiftCardBatchesPage";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);
beforeAll(() => initI18n("en"));

type Init = RequestInit & { json?: any };
let errors: ApiError[];
beforeEach(() => {
  errors = [];
  mocked.mockReset();
  mocked.mockImplementation(async (path: string) => {
    const e = errors.shift();
    if (e) throw e;
    if (path.startsWith("/api/gift-cards/batches")) return { id: "b1", name: "Christmas", card_count: 2, created_at: "2026-12-21T09:00:00Z" };
    throw new Error(`unexpected ${path}`);
  });
});

const open = () => renderAt("/gift-cards/batches", <Route path="/gift-cards/batches" element={<GiftCardBatchesPage />} />, ["gift_cards.manage"]);
const sent = (i = 0) => mocked.mock.calls[i] as [string, Init];

describe("GiftCardBatchesPage", () => {
  it("registers pasted codes, says how many, and clears them", async () => {
    open();
    await userEvent.type(screen.getByLabelText("Batch name"), "Christmas");
    await userEvent.type(screen.getByLabelText("Card codes, one per line"), "GIFT00000001\n\n GIFT00000002 \n");
    await userEvent.click(screen.getByRole("button", { name: "Register cards" }));
    expect(await screen.findByRole("status")).toHaveTextContent("2 cards registered");
    expect(sent()).toEqual(["/api/gift-cards/batches", { method: "POST", json: { name: "Christmas", codes: ["GIFT00000001", "GIFT00000002"] } }]);
    expect(screen.getByLabelText("Card codes, one per line")).toHaveValue("");
  });

  it("shows the position of a code that clashes, and keeps what was typed", async () => {
    errors = [new ApiError(409, "code_in_use", "x", { index: 1, kind: "member_card" })];
    open();
    await userEvent.type(screen.getByLabelText("Batch name"), "Christmas");
    await userEvent.type(screen.getByLabelText("Card codes, one per line"), "GIFT00000001\nGIFT00000002");
    await userEvent.click(screen.getByRole("button", { name: "Register cards" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Code number 2 is already used (member card)");
    expect(screen.getByLabelText("Card codes, one per line")).toHaveValue("GIFT00000001\nGIFT00000002");
  });

  it("shows the position of a repeated or invalid code", async () => {
    errors = [new ApiError(422, "code_duplicate", "x", { index: 4 }), new ApiError(422, "code_invalid", "x", { index: 0 })];
    open();
    await userEvent.type(screen.getByLabelText("Batch name"), "N");
    await userEvent.type(screen.getByLabelText("Card codes, one per line"), "GIFT00000001");
    await userEvent.click(screen.getByRole("button", { name: "Register cards" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Code number 5");
    await userEvent.click(screen.getByRole("button", { name: "Register cards" }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Code number 1"));
  });

  it("uploads a file of codes with the batch name", async () => {
    open();
    await userEvent.type(screen.getByLabelText("Batch name"), "Christmas");
    await userEvent.upload(screen.getByLabelText("Or a CSV file of codes"), new File(["GIFT00000001\n"], "cards.csv", { type: "text/csv" }));
    await userEvent.click(screen.getByRole("button", { name: "Register file" }));
    expect(await screen.findByRole("status")).toHaveTextContent("2 cards registered");
    const [path, init] = sent();
    expect(path).toBe("/api/gift-cards/batches/upload");
    const body = init.body as FormData;
    expect(body.get("name")).toBe("Christmas");
    expect(body.get("file")).toBeInstanceOf(File);
  });
});
