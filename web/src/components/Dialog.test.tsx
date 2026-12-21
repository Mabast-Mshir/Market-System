import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import { Dialog } from "./Dialog";

function Harness() {
  const [open, setOpen] = useState(false);
  return (
    <div id="app">
      <button onClick={() => setOpen(true)}>Open</button>
      <button>Behind</button>
      {open && (
        <Dialog title="Confirm" onClose={() => setOpen(false)}>
          <button>First</button>
          <input aria-label="Field" data-autofocus />
          <button>Last</button>
        </Dialog>
      )}
    </div>
  );
}

describe("Dialog", () => {
  it("moves focus inside on open and returns it to the opener on close", async () => {
    render(<Harness />);
    const opener = screen.getByRole("button", { name: "Open" });
    await userEvent.click(opener);
    expect(screen.getByLabelText("Field")).toHaveFocus();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(opener).toHaveFocus();
  });

  it("focuses the dialog itself when nothing is marked data-autofocus", async () => {
    render(
      <Dialog title="Plain" onClose={() => {}}>
        <button>Only</button>
      </Dialog>,
    );
    expect(screen.getByRole("dialog")).toHaveFocus();
  });

  it("wraps Tab and Shift+Tab inside the dialog", async () => {
    render(<Harness />);
    await userEvent.click(screen.getByRole("button", { name: "Open" }));
    await userEvent.tab(); // Field -> Last
    expect(screen.getByRole("button", { name: "Last" })).toHaveFocus();
    await userEvent.tab(); // wraps to First
    expect(screen.getByRole("button", { name: "First" })).toHaveFocus();
    await userEvent.tab({ shift: true }); // wraps back to Last
    expect(screen.getByRole("button", { name: "Last" })).toHaveFocus();
  });

  it("pulls focus back in when it is outside the dialog", async () => {
    render(<Harness />);
    await userEvent.click(screen.getByRole("button", { name: "Open" }));
    (document.querySelector("#app button") as HTMLElement).focus(); // jsdom ignores inert
    await userEvent.tab();
    expect(screen.getByRole("dialog")).toContainElement(document.activeElement as HTMLElement);
  });

  it("closes on Escape from anywhere, even when focus is outside", async () => {
    render(<Harness />);
    await userEvent.click(screen.getByRole("button", { name: "Open" }));
    (document.querySelector("#app button") as HTMLElement).focus();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("makes the page behind inert while open and restores it on close", async () => {
    const { container } = render(<Harness />);
    await userEvent.click(screen.getByRole("button", { name: "Open" }));
    expect(container).toHaveAttribute("inert");
    expect(container).toHaveAttribute("aria-hidden", "true");
    expect(screen.getByRole("dialog").closest("[inert]")).toBeNull();
    await userEvent.keyboard("{Escape}");
    expect(container).not.toHaveAttribute("inert");
    expect(container).not.toHaveAttribute("aria-hidden");
  });

  it("renders over a backdrop that sits above the page", async () => {
    render(<Harness />);
    await userEvent.click(screen.getByRole("button", { name: "Open" }));
    expect(screen.getByRole("dialog").parentElement).toHaveClass("dialog-backdrop");
  });
});
