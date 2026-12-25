import { ApiError, ApprovalCancelled } from "../api/client";

/** No answer, or one that may come after the server committed: the request may have been recorded. */
export function isUnknownOutcome(e: unknown): boolean {
  if (e instanceof ApprovalCancelled) return e.unanswered;
  return e instanceof ApiError && (e.status === 0 || e.status >= 500 || e.code === "invalid_response");
}

/** Whether the server's answer tells what became of a keyed request that was sent before without
 *  one: it looks for the key first. Not if it did not get that far (signed out, not allowed, busy). */
export function isSettled(e: unknown): boolean {
  return e instanceof ApiError && !isUnknownOutcome(e) && ![401, 403, 408, 429].includes(e.status);
}
