import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { beforeAll, describe, expect, it } from "vitest";
import { initI18n } from "../../i18n";
import { PinField } from "./PinField";

beforeAll(() => initI18n("en"));

function Host() {
  const [v, setV] = useState("");
  return <PinField label="PIN" value={v} onChange={setV} keypad />;
}

describe("Keypad", () => {
  it("types by mouse and deletes", async () => {
    render(<Host />);
    for (const d of ["1", "2", "3"]) await userEvent.click(screen.getByRole("button", { name: `Digit ${d}` }));
    expect(screen.getByLabelText("PIN")).toHaveValue("123");
    await userEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(screen.getByLabelText("PIN")).toHaveValue("12");
    await userEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(screen.getByLabelText("PIN")).toHaveValue("");
  });

  it("types digit keys and deletes with Backspace when a keypad button has focus", async () => {
    render(<Host />);
    screen.getByRole("button", { name: "Digit 5" }).focus();
    await userEvent.keyboard("4");
    await userEvent.keyboard("7");
    expect(screen.getByLabelText("PIN")).toHaveValue("47");
    await userEvent.keyboard("{Backspace}");
    expect(screen.getByLabelText("PIN")).toHaveValue("4");
  });

  it("types in the input itself, digits only, at most 8", async () => {
    render(<Host />);
    await userEvent.type(screen.getByLabelText("PIN"), "12a3456789");
    expect(screen.getByLabelText("PIN")).toHaveValue("12345678");
  });

  it("has large labelled buttons for every digit", () => {
    render(<Host />);
    for (let d = 0; d <= 9; d++) expect(screen.getByRole("button", { name: `Digit ${d}` })).toHaveAttribute("type", "button");
    expect(screen.getByRole("group", { name: "Numeric keypad" })).toBeInTheDocument();
  });
});
