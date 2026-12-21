import { render, screen, waitFor } from "@testing-library/react";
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

function Nested({ onRender }: { onRender?: () => void }) {
  const [a, setA] = useState(false);
  const [b, setB] = useState(false);
  onRender?.();
  return (
    <div id="app">
      <button onClick={() => setA(true)}>Open A</button>
      <button onClick={() => setB(true)}>Open B</button>
      <button onClick={() => { setA(false); setB(false); }}>Close both</button>
      {a && <Dialog title="A" onClose={() => setA(false)}><button>A button</button><button onClick={() => setA(false)}>Close A</button></Dialog>}
      {b && <Dialog title="B" onClose={() => setB(false)}><button>B button</button><button onClick={() => setB(false)}>Close B</button></Dialog>}
    </div>
  );
}

async function openBoth(container: HTMLElement) {
  // A opens first; B opens afterwards (B's opener is a page button, reached via the DOM)
  await userEvent.click(screen.getByRole("button", { name: "Open A" }));
  (container.querySelector("button:nth-of-type(2)") as HTMLElement).click();
  await screen.findByRole("dialog", { name: "B" });
}
const pageClean = (c: HTMLElement) => {
  expect(c).not.toHaveAttribute("inert");
  expect(c).not.toHaveAttribute("aria-hidden");
};

describe("nested Dialogs", () => {
  it("only the top dialog is interactive; inner closes first", async () => {
    const { container } = render(<Nested />);
    await openBoth(container);
    const dialogs = document.querySelectorAll('[role="dialog"]');
    const hostA = dialogs[0].closest("body > div")!;
    const hostB = dialogs[1].closest("body > div")!;
    expect(container).toHaveAttribute("inert");
    expect(hostA).toHaveAttribute("inert");
    expect(hostA).toHaveAttribute("aria-hidden", "true");
    expect(hostB).not.toHaveAttribute("inert");
    await userEvent.keyboard("{Escape}"); // closes B only
    expect(document.querySelectorAll('[role="dialog"]')).toHaveLength(1);
    expect(hostA).not.toHaveAttribute("inert");
    expect(container).toHaveAttribute("inert");
    await userEvent.keyboard("{Escape}");
    expect(document.querySelectorAll('[role="dialog"]')).toHaveLength(0);
    pageClean(container);
  });

  it("outer closes first: the page still ends with no aria-hidden and no inert", async () => {
    const { container } = render(<Nested />);
    await openBoth(container);
    const hostB = document.querySelectorAll('[role="dialog"]')[1].closest("body > div")!;
    // close A programmatically while B is on top
    (screen.getByRole("button", { name: "Close A", hidden: true })).click();
    await waitFor(() => expect(document.querySelectorAll('[role="dialog"]')).toHaveLength(1));
    expect(container).toHaveAttribute("inert");
    expect(hostB).not.toHaveAttribute("inert");
    await userEvent.keyboard("{Escape}");
    pageClean(container);
  });

  it("unmounting both at once restores the page", async () => {
    const { container } = render(<Nested />);
    await openBoth(container);
    (screen.getByRole("button", { name: "Close both", hidden: true })).click();
    await waitFor(() => expect(document.querySelectorAll('[role="dialog"]')).toHaveLength(0));
    pageClean(container);
  });

  it("keeps the page's own inert/aria-hidden values after all dialogs close", async () => {
    const { container } = render(<Nested />);
    container.setAttribute("aria-hidden", "false");
    await userEvent.click(screen.getByRole("button", { name: "Open A" }));
    await userEvent.keyboard("{Escape}");
    expect(container).toHaveAttribute("aria-hidden", "false");
    expect(container).not.toHaveAttribute("inert");
  });

  it("Tab trap acts on the top dialog only", async () => {
    const { container } = render(<Nested />);
    await openBoth(container);
    const bDialog = screen.getByRole("dialog", { name: "B" });
    await userEvent.tab();
    await userEvent.tab();
    await userEvent.tab();
    expect(bDialog).toContainElement(document.activeElement as HTMLElement);
  });
});
