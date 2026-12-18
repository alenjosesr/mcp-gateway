/**
 * The one way the UI talks to the backend.
 *
 * Rules from the backend (src/mcpgw/api/deps.py):
 * - the session is an HttpOnly cookie, so requests use credentials "same-origin";
 * - every change (non-GET) must carry `X-MCPGW-CSRF: 1`, or the backend answers 403;
 * - a 401 means "log in again"; the app listens for it and shows the login page.
 */

import type { AuthState } from "./types";

/** The auth state after the session ended: nobody, but company login stays as it was. */
export function loggedOut(old: AuthState | undefined): AuthState {
  return { setup_needed: old?.setup_needed ?? false, user: null, company_login: old?.company_login ?? null };
}

export class ApiError extends Error {
  status: number;
  detail: string;
  constructor(status: number, detail: string) {
    super(detail);
    this.status = status;
    this.detail = detail;
  }
}

/** The request was cancelled on purpose (an AbortSignal fired), not a failure. */
export class CancelledError extends Error {
  constructor() {
    super("Cancelled");
  }
}

type Listener = () => void;
const unauthorizedListeners = new Set<Listener>();

/** Called on every 401 except from the login and setup calls themselves. */
export function onUnauthorized(listener: Listener): () => void {
  unauthorizedListeners.add(listener);
  return () => unauthorizedListeners.delete(listener);
}

/** FastAPI errors are `{detail: string}` or, for validation errors, `{detail: [{loc, msg}]}`. */
export function readableDetail(body: unknown, status: number): string {
  if (body && typeof body === "object" && "detail" in body) {
    const detail = (body as { detail: unknown }).detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      return detail
        .map((item) => {
          if (item && typeof item === "object") {
            const loc = Array.isArray(item.loc)
              ? item.loc.filter((p: unknown) => p !== "body" && p !== "query").join(" › ")
              : "";
            const msg = String(item.msg ?? "is not valid").replace(/^Value error, /, "");
            return loc ? `${loc}: ${msg}` : msg;
          }
          return String(item);
        })
        .join("\n");
    }
  }
  if (status === 502 || status === 503 || status === 504)
    return "The gateway is not answering. Check that it is running, then try again.";
  return `The request failed with HTTP ${status}.`;
}

export async function api<T>(
  path: string,
  options: { method?: string; body?: unknown; quiet401?: boolean; signal?: AbortSignal } = {},
): Promise<T> {
  const method = options.method ?? "GET";
  const headers: Record<string, string> = { Accept: "application/json" };
  if (method !== "GET") headers["X-MCPGW-CSRF"] = "1";
  if (options.body !== undefined) headers["Content-Type"] = "application/json";
  let response: Response;
  try {
    response = await fetch(path, {
      method,
      headers,
      credentials: "same-origin",
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      signal: options.signal,
    });
  } catch (error) {
    if (options.signal?.aborted) throw new CancelledError();
    void error;
    throw new ApiError(0, "Can't reach the gateway. Check that it is running and your network.");
  }
  const text = await response.text();
  let body: unknown = null;
  if (text) {
    try {
      body = JSON.parse(text);
    } catch {
      body = text;
    }
  }
  if (!response.ok) {
    if (response.status === 401 && !options.quiet401) unauthorizedListeners.forEach((l) => l());
    throw new ApiError(response.status, readableDetail(body, response.status));
  }
  return body as T;
}

export const get = <T>(path: string) => api<T>(path);
export const post = <T>(path: string, body?: unknown, signal?: AbortSignal) =>
  api<T>(path, { method: "POST", body: body ?? {}, signal });
export const patch = <T>(path: string, body: unknown) => api<T>(path, { method: "PATCH", body });
export const put = <T>(path: string, body: unknown) => api<T>(path, { method: "PUT", body });
export const del = <T>(path: string) => api<T>(path, { method: "DELETE" });

export const enc = encodeURIComponent;
