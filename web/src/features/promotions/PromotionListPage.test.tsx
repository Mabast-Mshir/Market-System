import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { initI18n } from "../../i18n";
import { renderAt } from "../products/testUtils";
import { PromotionListPage } from "./PromotionListPage";
import { promotion } from "./testData";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

beforeAll(() => initI18n("en"));
beforeEach(() => {
  mocked.mockReset();
  mocked.mockImplementation(async (path: string) =>
    path.includes("cursor=")
      ? { items: [promotion({ id: "pr2", name: { en: "Second" } })], next_cursor: null }
      : { items: [promotion()], next_cursor: "abc" });
});

const show = () =>
  renderAt("/promotions", <Route path="/promotions" element={<PromotionListPage />} />, ["promotions.manage"]);

describe("PromotionListPage", () => {
  it("lists promotions in words, pages, and filters by status", async () => {
    show();
    const link = await screen.findByRole("link", { name: "Milk deal" });
    expect(link).toHaveAttribute("href", "/promotions/pr1");
    expect(screen.getByText("3 for $5.00")).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "Upcoming" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "New promotion" })).toHaveAttribute("href", "/promotions/new");
    await userEvent.click(screen.getByRole("button", { name: "Load more" }));
    expect(await screen.findByRole("link", { name: "Second" })).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Status"), "active");
    await waitFor(() => expect(mocked.mock.calls.at(-1)![0]).toBe("/api/promotions?status=active"));
  });
});
