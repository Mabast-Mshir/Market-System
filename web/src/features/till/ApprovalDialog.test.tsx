import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { beforeAll, describe, expect, it, vi } from "vitest";
import { ApiError, ApprovalCancelled, withApproval, type ApprovalIn } from "../../api/client";
import { createQueryClient } from "../../api/queryClient";
import { Dialog } from "../../components/Dialog";
import { initI18n } from "../../i18n";
import { ApprovalHost } from "./ApprovalDialog";

beforeAll(() => initI18n("en"));

const required = (permission?: string) =>
  new ApiError(403, "approval_required", "Supervisor approval is required", permission ? { permission } : null);
const invalid = () => new ApiError(403, "approval_invalid", "The approval was refused");

/** Runs withApproval(call) from a button and prints how it ended. */
function Harness({ call, permission, nested = false }: { call: (a: ApprovalIn | undefined) => Promise<string>; permission?: string; nested?: boolean }) {
  const [outcome, setOutcome] = useState("idle");
  const [open, setOpen] = useState(!nested);
  const run = () =>
    withApproval(call, permission).then(
      (r) => setOutcome(`done:${r}`),
      (e) => setOutcome(e instanceof ApprovalCancelled ? "cancelled" : `failed:${(e as ApiError).code}`),
    );
  return (
    <>
      <p role="status">{outcome}</p>
      {nested && <button onClick={() => setOpen(true)}>Open parent</button>}
      {open && (
        nested ? (
          <Dialog title="Parent" onClose={() => setOpen(false)}>
            <button onClick={run}>Go</button>
          </Dialog>
        ) : (
          <button onClick={run}>Go</button>
        )
      )}
    </>
  );
}

function setup(ui: React.ReactElement) {
  const queryClient = createQueryClient();
  const result = render(
    <QueryClientProvider client={queryClient}>
      <ApprovalHost>{ui}</ApprovalHost>
    </QueryClientProvider>,
  );
  return { ...result, queryClient };
}
const outcome = () => screen.getByRole("status", { hidden: true }); // the page is inert behind a dialog
const approvalDialog = () => screen.getByRole("dialog", { name: "Supervisor approval" });
async function enter(username: string, pin: string) {
  const d = approvalDialog();
  await userEvent.clear(within(d).getByLabelText("Supervisor username"));
  await userEvent.type(within(d).getByLabelText("Supervisor username"), username);
  await userEvent.type(within(d).getByLabelText("PIN"), pin);
  await userEvent.click(within(d).getByRole("button", { name: "Approve" }));
}

describe("withApproval", () => {
  it("withApproval retries once with supervisor approval", async () => {
    const call = vi.fn(async (a: ApprovalIn | undefined) => {
      if (!a) throw required("till.cash_movement");
      return "ok";
    });
    setup(<Harness call={call} />);
    await userEvent.click(screen.getByRole("button", { name: "Go" }));
    expect(approvalDialog()).toHaveTextContent("Cash movements"); // the permission named by the server
    expect(call).toHaveBeenCalledTimes(1);
    await enter("sam", "5678");
    await waitFor(() => expect(outcome()).toHaveTextContent("done:ok"));
    expect(call).toHaveBeenCalledTimes(2);
    expect(call).toHaveBeenLastCalledWith({ username: "sam", pin: "5678" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("uses the permission argument when the server names none", async () => {
    const call = async (a: ApprovalIn | undefined) => {
      if (!a) throw required();
      return "ok";
    };
    setup(<Harness call={call} permission="till.void_basket" />);
    await userEvent.click(screen.getByRole("button", { name: "Go" }));
    expect(approvalDialog()).toHaveTextContent("Void a basket");
  });

  it("passes any other error through without a dialog", async () => {
    const call = vi.fn(async () => { throw new ApiError(422, "amount_invalid", "x"); });
    setup(<Harness call={call} />);
    await userEvent.click(screen.getByRole("button", { name: "Go" }));
    await waitFor(() => expect(outcome()).toHaveTextContent("failed:amount_invalid"));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(call).toHaveBeenCalledTimes(1);
  });

  it("on approval_invalid shows the message, keeps the username and lets the supervisor try again (no automatic loop)", async () => {
    const call = vi.fn(async (a: ApprovalIn | undefined) => {
      if (!a) throw required("till.cash_movement");
      if (a.pin !== "5678") throw invalid();
      return "ok";
    });
    setup(<Harness call={call} />);
    await userEvent.click(screen.getByRole("button", { name: "Go" }));
    await enter("sam", "0000");
    expect(await within(approvalDialog()).findByRole("alert")).toHaveTextContent("The approval was refused: wrong supervisor username or PIN");
    expect(call).toHaveBeenCalledTimes(2); // original + one retry, nothing more
    const d = approvalDialog();
    expect(within(d).getByLabelText("Supervisor username")).toHaveValue("sam");
    expect(within(d).getByLabelText("PIN")).toHaveValue("");
    expect(outcome()).toHaveTextContent("idle");
    await userEvent.type(within(d).getByLabelText("PIN"), "5678");
    await userEvent.click(within(d).getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(outcome()).toHaveTextContent("done:ok"));
    expect(call).toHaveBeenCalledTimes(3);
  });

  it("rejects with a distinct cancelled error when the dialog is cancelled", async () => {
    const call = vi.fn(async (a: ApprovalIn | undefined) => {
      if (!a) throw required("till.cash_movement");
      return "ok";
    });
    setup(<Harness call={call} />);
    await userEvent.click(screen.getByRole("button", { name: "Go" }));
    await userEvent.click(within(approvalDialog()).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(outcome()).toHaveTextContent("cancelled"));
    expect(call).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("closes and passes on a non-approval failure of the retry", async () => {
    const call = async (a: ApprovalIn | undefined) => {
      if (!a) throw required("till.cash_movement");
      throw new ApiError(409, "no_shift", "x");
    };
    setup(<Harness call={call} />);
    await userEvent.click(screen.getByRole("button", { name: "Go" }));
    await enter("sam", "5678");
    await waitFor(() => expect(outcome()).toHaveTextContent("failed:no_shift"));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("works on top of another open Dialog (nested stack)", async () => {
    const call = async (a: ApprovalIn | undefined) => {
      if (!a) throw required("till.cash_movement");
      return "ok";
    };
    setup(<Harness call={call} nested />);
    await userEvent.click(screen.getByRole("button", { name: "Open parent" }));
    await userEvent.click(within(screen.getByRole("dialog", { name: "Parent" })).getByRole("button", { name: "Go" }));
    const top = approvalDialog();
    expect(screen.getAllByRole("dialog", { hidden: true })).toHaveLength(2);
    expect(screen.getByRole("dialog", { name: "Parent", hidden: true }).closest("[inert]")).not.toBeNull();
    expect(top.closest("[inert]")).toBeNull();
    // Escape closes only the top dialog and cancels the approval; the parent stays open
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(outcome()).toHaveTextContent("cancelled"));
    expect(screen.getByRole("dialog", { name: "Parent" })).toBeInTheDocument();
    expect(screen.getByRole("dialog", { name: "Parent" }).closest("[inert]")).toBeNull();
    // second time: approve; the parent is still there afterwards
    await userEvent.click(within(screen.getByRole("dialog", { name: "Parent" })).getByRole("button", { name: "Go" }));
    await enter("sam", "5678");
    await waitFor(() => expect(outcome()).toHaveTextContent("done:ok"));
    expect(screen.getAllByRole("dialog")).toHaveLength(1);
    expect(screen.getByRole("dialog", { name: "Parent" })).toBeInTheDocument();
  });
});

describe("approval PIN hygiene", () => {
  it("approval PIN cleared after close", async () => {
    const call = async (a: ApprovalIn | undefined) => {
      if (!a) throw required("till.cash_movement");
      return "ok";
    };
    const { queryClient } = setup(<Harness call={call} />);
    await userEvent.click(screen.getByRole("button", { name: "Go" }));
    const pin = within(approvalDialog()).getByLabelText("PIN");
    expect(pin).toHaveAttribute("type", "password");
    expect(pin).toHaveAttribute("inputmode", "numeric");
    expect(pin).toHaveAttribute("autocomplete", "off");
    await userEvent.type(pin, "4821");
    await userEvent.click(within(approvalDialog()).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await userEvent.click(screen.getByRole("button", { name: "Go" }));
    expect(within(approvalDialog()).getByLabelText("PIN")).toHaveValue("");
    expect(within(approvalDialog()).getByLabelText("Supervisor username")).toHaveValue("");
    await waitFor(() => expect(queryClient.getMutationCache().getAll()).toHaveLength(0));
  });

  it("the PIN is held only in the pending mutation and is in no cache, storage, URL or console afterwards", async () => {
    const spies = (["log", "info", "warn", "error", "debug"] as const).map((m) => vi.spyOn(console, m).mockImplementation(() => {}));
    let release!: () => void;
    const call = async (a: ApprovalIn | undefined) => {
      if (!a) throw required("till.cash_movement");
      await new Promise<void>((r) => { release = r; });
      return "ok";
    };
    const { queryClient } = setup(<Harness call={call} />);
    await userEvent.click(screen.getByRole("button", { name: "Go" }));
    await enter("sam", "4821");
    await waitFor(() => expect(queryClient.getMutationCache().getAll()).toHaveLength(1));
    expect(queryClient.getMutationCache().getAll()[0].options.gcTime).toBe(0);
    expect(within(approvalDialog()).getByLabelText("PIN")).toHaveValue("");
    release();
    await waitFor(() => expect(outcome()).toHaveTextContent("done:ok"));
    await waitFor(() => expect(queryClient.getMutationCache().getAll()).toHaveLength(0));
    const everything = JSON.stringify([
      queryClient.getQueryCache().getAll().map((q) => [q.queryKey, q.state.data]),
      Object.entries(localStorage), Object.entries(sessionStorage), window.location.href,
      spies.map((s) => s.mock.calls),
    ]);
    expect(everything).not.toContain("4821");
    spies.forEach((s) => s.mockRestore());
  });

  it("after a refused attempt the PIN is cleared and no mutation keeps it", async () => {
    const call = async (a: ApprovalIn | undefined) => {
      if (!a) throw required("till.cash_movement");
      throw invalid();
    };
    const { queryClient } = setup(<Harness call={call} />);
    await userEvent.click(screen.getByRole("button", { name: "Go" }));
    await enter("sam", "4821");
    await screen.findByRole("alert");
    expect(JSON.stringify(queryClient.getMutationCache().getAll().map((m) => m.state.variables ?? null))).not.toContain("4821");
    expect(within(approvalDialog()).getByLabelText("PIN")).toHaveValue("");
  });

  it("when the approver lacks a higher permission the server names, the dialog asks again for it", async () => {
    const call = vi.fn(async (a: ApprovalIn | undefined) => {
      if (!a) throw required("refunds.issue");
      if (a.username === "sue") throw required("refunds.large");
      return "ok";
    });
    setup(<Harness call={call} />);
    await userEvent.click(screen.getByRole("button", { name: "Go" }));
    expect(within(approvalDialog()).getByText(/Issue refunds/)).toBeInTheDocument();
    await enter("sue", "1111");
    const alert = await within(approvalDialog()).findByRole("alert");
    expect(alert).toHaveTextContent("Large refunds");
    expect(within(approvalDialog()).getByText(/A supervisor must approve this: Large refunds/)).toBeInTheDocument();
    await enter("max", "2222");
    await waitFor(() => expect(outcome()).toHaveTextContent("done:ok"));
    expect(call).toHaveBeenCalledTimes(3);
  });
});
