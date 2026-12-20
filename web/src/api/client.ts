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
  try {
    res = await fetch(path, { ...rest, body, headers, credentials: "same-origin" });
  } catch {
    throw new ApiError(0, "network_error", "Could not reach the server");
  }
  const { data, invalid } = await readBody(res);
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
