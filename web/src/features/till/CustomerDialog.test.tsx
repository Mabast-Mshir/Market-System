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
  basket = new FakeBasket();
  basket.attach(server);
});

const key = (k: string) => fireEvent.keyDown(document.activeElement ?? document.body, { key: k });
const calls = (method: string, path: string) => server.calls.filter((c) => c.method === method && c.path === path);
async function openCustomer() {
  await screen.findByRole("textbox", { name: "Scan a barcode" });
  key("F5");
  return screen.findByRole("dialog", { name: "Customer" });
}
const header = () => screen.getByRole("group", { name: "Member" });

describe("CustomerDialog", () => {
  it("phone lookup posts digits, shows the masked match and clears the input", async () => {
    renderTill();
    const dlg = await openCustomer();
    const phone = within(dlg).getByLabelText("Phone number");
    await userEvent.type(phone, "0770 090-0111{Enter}");
    const match = await within(dlg).findByRole("button", { name: /Layla Hassan/ });
    expect(match).toHaveTextContent("•••• 0111");
    expect(match).not.toHaveTextContent("07700900111");
    expect(calls("POST", "/api/till/customers/lookup")[0].json).toEqual({ phone: "07700900111" });
    expect(phone).toHaveValue("");
    expect(server.calls.every((c) => !c.path.includes("0900"))).toBe(true);
  });

  it("keeps the + of a country code, which tells a phone from a card number", async () => {
    renderTill();
    const dlg = await openCustomer();
    await userEvent.type(within(dlg).getByLabelText("Phone number"), "+964 (770) 000-0002{Enter}");
    await waitFor(() => expect(calls("POST", "/api/till/customers/lookup")[0].json).toEqual({ phone: "+9647700000002" }));
  });

  it("choosing a match attaches it: name and points in the basket header, and Remove", async () => {
    renderTill();
    const dlg = await openCustomer();
    await userEvent.type(within(dlg).getByLabelText("Member card"), "member77{Enter}");
    expect(calls("POST", "/api/till/customers/lookup")[0].json).toEqual({ card_code: "member77" });
    await userEvent.click(await within(dlg).findByRole("button", { name: /Layla Hassan/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(calls("POST", "/api/baskets/current/customer")[0].json).toEqual({ customer_id: "c1" });
    expect(header()).toHaveTextContent("Layla Hassan");
    expect(header()).toHaveTextContent("250 points");
    await userEvent.click(within(header()).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(screen.queryByRole("group", { name: "Member" })).toBeNull());
    expect(calls("DELETE", "/api/baskets/current/customer")).toHaveLength(1);
  });

  it("says when nothing matches, and shows the server's refusal", async () => {
    renderTill();
    const dlg = await openCustomer();
    await userEvent.type(within(dlg).getByLabelText("Phone number"), "07000000000{Enter}");
    expect(await within(dlg).findByText("No member found")).toBeInTheDocument();
    basket.customerError = new ApiError(422, "phone_invalid", "x");
    await userEvent.type(within(dlg).getByLabelText("Phone number"), "1{Enter}");
    expect(await within(dlg).findByRole("alert")).toHaveTextContent("7 to 15 digits");
  });

  it("offers New member only with customers.enrol", async () => {
    renderTill();
    const dlg = await openCustomer();
    expect(within(dlg).queryByRole("button", { name: "New member" })).toBeNull();
  });

  it("a scanned member card attaches and shows a toast", async () => {
    renderTill();
    await userEvent.type(await screen.findByRole("textbox", { name: "Scan a barcode" }), "MEMBER77{Enter}");
    expect(await screen.findByRole("status", { name: "Notice" })).toHaveTextContent("Member added: Layla Hassan");
    await waitFor(() => expect(header()).toHaveTextContent("250 points"));
  });

  it("shows no balance while loyalty is off", async () => {
    basket.members[0].points = null as unknown as number;
    renderTill();
    await userEvent.type(await screen.findByRole("textbox", { name: "Scan a barcode" }), "MEMBER77{Enter}");
    await waitFor(() => expect(header()).toHaveTextContent("Layla Hassan"));
    expect(header()).not.toHaveTextContent("points");
  });
});
