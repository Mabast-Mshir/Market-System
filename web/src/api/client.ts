import type { components } from "./schema";

/** Error thrown for every failed API call; `code` follows the server's error contract. */
export class ApiError extends Error {
  status: number;
  code: string;
  details: unknown;

  constructor(status: number, code: string, message: string, details: unknown = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

export type ApiInit = RequestInit & { json?: unknown };

type Body = { data: unknown; invalid: boolean };

async function readBody(res: Response): Promise<Body> {
  const text = await res.text();
  if (text === "") return { data: undefined, invalid: false };
  try {
    return { data: JSON.parse(text), invalid: false };
  } catch {
    return { data: undefined, invalid: true }; // e.g. an HTML error page from a proxy
  }
}

/**
 * Fetches an /api path. Resolves with the parsed JSON body (undefined for an empty body,
 * e.g. 204); rejects with ApiError for non-2xx responses and for network failures.
 */
export async function apiFetch<T>(path: string, init: ApiInit = {}): Promise<T> {
  const { json, headers: initHeaders, ...rest } = init;
  const headers = new Headers(initHeaders);
  let body = rest.body;
  if (json !== undefined) {
    body = JSON.stringify(json);
    headers.set("content-type", "application/json");
  }
  let res: Response;
  let answer: Body;
  try {
    res = await fetch(path, { ...rest, body, headers, credentials: "same-origin" });
    answer = await readBody(res); // the connection may also break here
  } catch {
    throw new ApiError(0, "network_error", "Could not reach the server");
  }
  const { data, invalid } = answer;
  if (!res.ok) {
    const err = (data as { error?: { code?: string; message?: string; details?: unknown } } | undefined)?.error;
    throw new ApiError(
      res.status,
      err?.code ?? `http_${res.status}`,
      err?.message ?? (res.statusText || `HTTP ${res.status}`),
      err?.details ?? null,
    );
  }
  if (invalid) throw new ApiError(res.status, "invalid_response", "The server sent an unreadable response");
  return data as T;
}

export type ApprovalIn = components["schemas"]["ApprovalIn"];

/**
 * Thrown by withApproval when the supervisor dialog was cancelled; callers may ignore it, unless
 * `unanswered`: the approved request was already on its way, so it may have been carried out.
 */
export class ApprovalCancelled extends Error {
  unanswered: boolean;

  constructor(unanswered = false) {
    super("Approval cancelled");
    this.name = "ApprovalCancelled";
    this.unanswered = unanswered;
  }
}

/**
 * Asks a supervisor for approval and runs `run(approval)` for each attempt (the dialog shows
 * an `approval_invalid` failure and lets the supervisor try again). Resolves with run's
 * result, rejects with ApprovalCancelled when dismissed, or with any other error run threw.
 */
export type ApprovalPrompter = (
  permission: string | undefined,
  run: (approval: ApprovalIn) => Promise<unknown>,
) => Promise<unknown>;

let prompter: ApprovalPrompter | null = null;

/** The till app registers its dialog host here; returns the function that unregisters it. */
export function setApprovalPrompter(p: ApprovalPrompter): () => void {
  prompter = p;
  return () => {
    if (prompter === p) prompter = null;
  };
}

export function isApprovalRequired(e: unknown): e is ApiError {
  return e instanceof ApiError && e.status === 403 && e.code === "approval_required";
}

/**
 * Runs `call(undefined)`. When the server answers 403 approval_required, opens the supervisor
 * dialog (for the permission named in the error's details, else `permission`) and runs
 * `call(approval)` once per approval the supervisor enters.
 */
export async function withApproval<T>(
  call: (approval: ApprovalIn | undefined) => Promise<T>,
  permission?: string,
): Promise<T> {
  try {
    return await call(undefined);
  } catch (e) {
    if (!isApprovalRequired(e) || prompter === null) throw e;
    const named = (e.details as { permission?: unknown } | null)?.permission;
    return (await prompter(typeof named === "string" ? named : permission, call)) as T;
  }
}
