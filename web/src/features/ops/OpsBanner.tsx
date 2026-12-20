import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";

export const OPS_POLL_MS = 5 * 60 * 1000;

type JobStatus = {
  name: string;
  last_run_at: string | null;
  last_ok_at: string | null;
  last_ok: boolean | null;
  stale: boolean;
};

/**
 * Warning for a failed or overdue background job. It is a polite live region (role="status"),
 * not an alert: it is standing state that can sit on every screen for days, and an assertive
 * announcement on every poll would interrupt the work in progress.
 * Fetches only for users who may manage settings; for everyone else no request is made.
 */
export function OpsBanner() {
  const { t } = useTranslation();
  const { can } = useAuth();
  const allowed = can("settings.manage");
  const query = useQuery({
    queryKey: ["ops", "status"],
    queryFn: () => apiFetch<{ jobs: JobStatus[] }>("/api/ops/status"),
    enabled: allowed,
    refetchInterval: OPS_POLL_MS,
  });
  if (!allowed) return null;
  if (query.isError && !query.data) {
    return <div role="status" className="banner banner--warning">{t("ops.unavailable")}</div>;
  }
  const problems = (query.data?.jobs ?? []).filter((j) => j.stale || j.last_ok === false);
  if (problems.length === 0) return null;

  const line = (j: JobStatus) => {
    const failed = j.last_ok === false;
    if (j.name === "backup") {
      if (failed) return t("ops.backupFailed");
      return j.last_ok_at === null ? t("ops.backupNever") : t("ops.backupStale");
    }
    const job = t(`ops.job.${j.name}`, { defaultValue: j.name });
    return failed ? t("ops.jobFailed", { job }) : t("ops.jobStale", { job });
  };

  return (
    <div role="status" className="banner banner--warning">
      <strong>{t("ops.title", { count: problems.length })}</strong>
      <ul>
        {problems.map((j) => (
          <li key={j.name}>{line(j)}</li>
        ))}
      </ul>
    </div>
  );
}
