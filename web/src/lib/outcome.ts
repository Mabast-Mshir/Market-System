import { ApiError, ApprovalCancelled } from "../api/client";

/** No answer, or one that may come after the server committed: the request may have been recorded. */
export function isUnknownOutcome(e: unknown): boolean {
  if (e instanceof ApprovalCancelled) return e.unanswered;
  return e instanceof ApiError && (e.status === 0 || e.status >= 500 || e.code === "invalid_response");
}
