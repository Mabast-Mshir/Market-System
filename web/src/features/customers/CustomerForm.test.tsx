import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import { initI18n } from "../../i18n";
import { CustomerForm } from "./CustomerForm";
import { CUSTOMER } from "./testData";

beforeAll(() => initI18n("en"));

describe("CustomerForm", () => {
  it("sends only what changed; an emptied field becomes null and an empty new card leaves it", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    render(<CustomerForm customer={CUSTOMER} onSave={onSave} onClose={() => {}} />);
    expect(screen.getByLabelText("New member card")).toHaveValue("");
    await userEvent.clear(screen.getByLabelText("Email"));
    await userEvent.click(screen.getByLabelText("Marketing messages"));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(onSave).toHaveBeenCalledWith({ email: null, marketing_consent: true }));
  });

  it("replaces or removes the member card", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    const { unmount } = render(<CustomerForm customer={CUSTOMER} onSave={onSave} onClose={() => {}} />);
    await userEvent.type(screen.getByLabelText("New member card"), "NEWCARD1{Enter}");
    await waitFor(() => expect(onSave).toHaveBeenLastCalledWith({ card_code: "NEWCARD1" }));
    unmount();
    render(<CustomerForm customer={CUSTOMER} onSave={onSave} onClose={() => {}} />);
    await userEvent.click(screen.getByLabelText("Remove the member card"));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(onSave).toHaveBeenLastCalledWith({ card_code: null }));
  });

  it("shows the server's refusal", async () => {
    const onSave = vi.fn().mockRejectedValue(new ApiError(422, "contact_required", "x"));
    render(<CustomerForm customer={CUSTOMER} onSave={onSave} onClose={() => {}} />);
    await userEvent.clear(screen.getByLabelText("Name"));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("phone number, an e-mail or a member card");
  });
});
