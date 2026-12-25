import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { initI18n } from "../../i18n";
import { renderAt } from "../products/testUtils";
import { OpsBanner, OPS_POLL_MS } from "./OpsBanner";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

beforeAll(() => initI18n("en"));

const job = (name: string, over: Record<string, unknown> = {}) => ({
  name, last_run_at: "2026-12-20T02:30:00Z", last_ok_at: "2026-12-20T02:30:00Z", last_ok: true, stale: false,
  detail: null, ...over,
});
let jobs: ReturnType<typeof job>[] = [];

beforeEach(() => {
  mocked.mockReset();
  jobs = [job("partitions"), job("backup")];
  mocked.mockImplementation(async () => ({ jobs }));
});
afterEach(() => vi.useRealTimers());

const routes = <Route path="/" element={<OpsBanner />} />;

describe("OpsBanner", () => {
  it("names backups when the backup job is stale", async () => {
    jobs = [job("backup", { stale: true })];
    renderAt("/", routes, ["settings.manage"]);
    const banner = await screen.findByRole("status");
    expect(banner).toHaveTextContent(/No backup in 36 hours/);
    expect(mocked).toHaveBeenCalledWith("/api/ops/status", { headers: { "X-Background-Poll": "1" } });
  });

  it("says the last backup failed when the latest run failed", async () => {
    jobs = [job("backup", { last_ok: false, stale: false })];
    renderAt("/", routes, ["settings.manage"]);
    expect(await screen.findByRole("status")).toHaveTextContent(/Last backup failed/);
  });

  it("says no backup has completed when there has never been a success", async () => {
    jobs = [job("backup", { last_ok: null, last_ok_at: null, last_run_at: null, stale: true })];
    renderAt("/", routes, ["settings.manage"]);
    expect(await screen.findByRole("status")).toHaveTextContent(/No backup has completed yet/);
  });

  it("shows several problems as one line, the most urgent named, with the rest on request", async () => {
    jobs = [job("partitions", { stale: true }), job("verify_ledger", { last_ok: false }), job("disk_space", { last_ok: false }), job("backup", { last_ok: false })];
    renderAt("/", routes, ["settings.manage"]);
    const banner = await screen.findByRole("status");
    expect(banner).toHaveTextContent("4 system checks need attention");
    expect(banner).toHaveTextContent(/Last backup failed/);
    expect(banner).toHaveTextContent(/Disk space is low/);
    expect(banner).not.toHaveTextContent("Partition maintenance");
    expect(banner).not.toHaveTextContent("Ledger verification");
    const show = screen.getByRole("button", { name: "Show details" });
    expect(show).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(show);
    const hide = screen.getByRole("button", { name: "Hide details" });
    expect(hide).toHaveAttribute("aria-expanded", "true");
    expect(screen.getAllByRole("listitem").map((l) => l.textContent)).toEqual([
      expect.stringMatching(/Last backup failed/), expect.stringMatching(/Disk space is low/),
      "Ledger verification failed on its last run.", "Partition maintenance is overdue.",
    ]);
    await userEvent.click(hide);
    expect(screen.queryByRole("listitem")).toBeNull();
  });

  it("names a failed job before one that is only late", async () => {
    jobs = [job("partitions", { stale: true }), job("verify_ledger", { last_ok: false })];
    renderAt("/", routes, ["settings.manage"]);
    const banner = await screen.findByRole("status");
    expect(banner).toHaveTextContent("Ledger verification failed on its last run.");
    expect(banner).not.toHaveTextContent("Partition maintenance");
  });

  it("names two failed jobs and counts the rest", async () => {
    jobs = [job("partitions", { stale: true }), job("verify_ledger", { last_ok: false }), job("restore_check", { last_ok: false }), job("daily_sales", { last_ok: false })];
    renderAt("/", routes, ["settings.manage"]);
    const banner = await screen.findByRole("status");
    expect(banner).toHaveTextContent("4 system checks need attention: Ledger verification failed on its last run. Restore check failed on its last run. And 2 more.");
    await userEvent.click(screen.getByRole("button", { name: "Show details" }));
    expect(banner).not.toHaveTextContent("And 2 more");
  });

  it("names a failed job beside a failed backup", async () => {
    jobs = [job("verify_ledger", { last_ok: false }), job("backup", { last_ok: false })];
    renderAt("/", routes, ["settings.manage"]);
    const banner = await screen.findByRole("status");
    expect(banner).toHaveTextContent(/Last backup failed.*Ledger verification failed/);
    expect(banner).not.toHaveTextContent(/more/);
  });

  it("keeps one problem on one line, without a button", async () => {
    jobs = [job("verify_ledger", { stale: true })];
    renderAt("/", routes, ["settings.manage"]);
    expect(await screen.findByRole("status")).toHaveTextContent("Ledger verification is overdue.");
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.queryByRole("list")).toBeNull();
  });

  it("lists each other stale or failed job by name", async () => {
    jobs = [job("verify_ledger", { stale: true }), job("restore_check", { last_ok: false }), job("backup")];
    renderAt("/", routes, ["settings.manage"]);
    const banner = await screen.findByRole("status");
    await userEvent.click(screen.getByRole("button", { name: "Show details" }));
    expect(banner).toHaveTextContent("Ledger verification");
    expect(banner).toHaveTextContent("Restore check");
    expect(banner).not.toHaveTextContent(/backup/i);
  });

  it("marks every poll as a background poll so it does not keep the session alive", async () => {
    renderAt("/", routes, ["settings.manage"]);
    await waitFor(() => expect(mocked).toHaveBeenCalled());
    for (const [, init] of mocked.mock.calls) {
      expect(new Headers((init as RequestInit).headers).get("X-Background-Poll")).toBe("1");
    }
  });

  it("says a job that never ran has not run yet, not that it is overdue", async () => {
    jobs = [job("partitions", { last_ok: null, last_ok_at: null, last_run_at: null, stale: true }),
      job("verify_ledger", { stale: true }), job("backup")];
    renderAt("/", routes, ["settings.manage"]);
    const banner = await screen.findByRole("status");
    await userEvent.click(screen.getByRole("button", { name: "Show details" }));
    expect(banner).toHaveTextContent("Partition maintenance has not run yet.");
    expect(banner).not.toHaveTextContent("Partition maintenance is overdue");
    expect(banner).toHaveTextContent("Ledger verification is overdue.");
  });

  it("warns about low disk space when the disk check fails", async () => {
    jobs = [job("disk_space", { last_ok: false }), job("backup")];
    renderAt("/", routes, ["settings.manage"]);
    expect(await screen.findByRole("status")).toHaveTextContent(/Disk space is low/);
  });

  it("is absent when every job is ok", async () => {
    renderAt("/", routes, ["settings.manage"]);
    await waitFor(() => expect(mocked).toHaveBeenCalled());
    await act(async () => {});
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("makes no request at all without settings.manage", async () => {
    jobs = [job("backup", { stale: true })];
    renderAt("/", routes, ["catalogue.view"]);
    await act(async () => {});
    expect(mocked).not.toHaveBeenCalled();
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("polls every five minutes", async () => {
    expect(OPS_POLL_MS).toBe(300_000);
    vi.useFakeTimers({ shouldAdvanceTime: true });
    renderAt("/", routes, ["settings.manage"]);
    await waitFor(() => expect(mocked).toHaveBeenCalledTimes(1));
    jobs = [job("backup", { stale: true })];
    await act(async () => {
      await vi.advanceTimersByTimeAsync(OPS_POLL_MS + 1000);
    });
    expect(mocked.mock.calls.length).toBeGreaterThanOrEqual(2);
    expect(await screen.findByRole("status")).toHaveTextContent(/No backup/);
  });
});
