import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import { initI18n } from "../../i18n";
import { FakeBasket } from "./sellTestUtils";
import { FakeServer, renderTill, SHIFT } from "./testUtils";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

beforeAll(() => initI18n("en"));
let server: FakeServer;
let basket: FakeBasket;
beforeEach(() => {
  server = new FakeServer();
  server.attach(mocked);
  server.signedIn = true;
  server.shift = { ...SHIFT };
  server.permissions = ["till.sell", "customers.enrol"];
  basket = new FakeBasket();
  basket.attach(server);
});

const calls = (method: string, path: string) => server.calls.filter((c) => c.method === method && c.path === path);
async function openEnrol() {
  await screen.findByRole("textbox", { name: "Scan a barcode" });
  fireEvent.keyDown(document.body, { key: "F5" });
  const dlg = await screen.findByRole("dialog", { name: "Customer" });
  await userEvent.click(within(dlg).getByRole("button", { name: "New member" }));
  return screen.findByRole("dialog", { name: "New member" });
}

describe("EnrolDialog", () => {
  it("enrols and attaches the new member", async () => {
    renderTill();
    const dlg = await openEnrol();
    expect(within(dlg).getByRole("button", { name: "Add member" })).toBeDisabled();
    await userEvent.type(within(dlg).getByLabelText("Name"), "Omar");
    await userEvent.type(within(dlg).getByLabelText("Phone number"), "07900 111222");
    await userEvent.click(within(dlg).getByLabelText("Send receipts by email"));
    await userEvent.click(within(dlg).getByRole("button", { name: "Add member" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(calls("POST", "/api/till/customers")[0].json).toEqual({
      name: "Omar", phone: "07900 111222", email: null, card_code: null, email_receipts: true, marketing_consent: false,
    });
    expect(calls("POST", "/api/baskets/current/customer")[0].json).toEqual({ customer_id: "c2" });
    expect(screen.getByRole("group", { name: "Member" })).toHaveTextContent("Omar");
  });

  it("shows the server's refusal and stays open", async () => {
    renderTill();
    const dlg = await openEnrol();
    basket.customerError = new ApiError(409, "code_in_use", "x");
    await userEvent.type(within(dlg).getByLabelText("Name"), "Omar");
    await userEvent.type(within(dlg).getByLabelText("Member card"), "MEMBER77{Enter}");
    expect(await within(dlg).findByRole("alert")).toHaveTextContent("already used");
    expect(calls("POST", "/api/baskets/current/customer")).toHaveLength(0);
  });

  it("after an unanswered request it says to look the member up first", async () => {
    renderTill();
    const dlg = await openEnrol();
    basket.customerError = new ApiError(0, "network_error", "x");
    await userEvent.type(within(dlg).getByLabelText("Name"), "Omar");
    await userEvent.type(within(dlg).getByLabelText("Phone number"), "07900111222{Enter}");
    expect(await within(dlg).findByRole("alert")).toHaveTextContent("may have been added");
  });
});
