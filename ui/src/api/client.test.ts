import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, onUnauthorized, readableDetail } from "./client";

afterEach(() => vi.unstubAllGlobals());

describe("readableDetail", () => {
  it("passes plain FastAPI details through", () => {
    expect(readableDetail({ detail: "No server is called x." }, 404)).toBe("No server is called x.");
  });
  it("turns validation errors into readable lines", () => {
    const body = { detail: [{ loc: ["body", "name"], msg: "Value error, Server names use lowercase letters" }, { loc: ["body", "url"], msg: "Field required" }] };
    expect(readableDetail(body, 422)).toBe("name: Server names use lowercase letters\nurl: Field required");
  });
  it("explains gateway outages", () => {
    expect(readableDetail(null, 502)).toMatch(/not answering/);
  });
});

describe("api", () => {
  it("sends the CSRF header on changes and the cookie on every call", async () => {
    const fetch = vi.fn().mockImplementation(async () => new Response("{}", { status: 200 }));
    vi.stubGlobal("fetch", fetch);
    await api("/api/servers", { method: "POST", body: { a: 1 } });
    const [, init] = fetch.mock.calls[0];
    expect(init.headers["X-MCPGW-CSRF"]).toBe("1");
    expect(init.credentials).toBe("same-origin");
    await api("/api/servers");
    expect(fetch.mock.calls[1][1].headers["X-MCPGW-CSRF"]).toBeUndefined();
  });

  it("tells listeners about a 401, except when asked to stay quiet", async () => {
    vi.stubGlobal("fetch", vi.fn().mockImplementation(async () => new Response('{"detail":"Please log in."}', { status: 401 })));
    const seen = vi.fn();
    const stop = onUnauthorized(seen);
    await expect(api("/api/overview")).rejects.toBeInstanceOf(ApiError);
    expect(seen).toHaveBeenCalledTimes(1);
    await expect(api("/api/auth/login", { method: "POST", body: {}, quiet401: true })).rejects.toThrow("Please log in.");
    expect(seen).toHaveBeenCalledTimes(1);
    stop();
  });

  it("explains a network failure", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    await expect(api("/api/overview")).rejects.toThrow(/Can't reach the gateway/);
  });
});
