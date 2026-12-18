/** Render a page the way main.tsx does (data router, query client, toasts) with a fake backend. */
import type { ReactNode } from "react";
import { render } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryRouter, Link, RouterProvider } from "react-router-dom";
import { vi } from "vitest";
import { ToastProvider } from "../components/ui/overlay";

type Handler = (body: unknown, path: string) => unknown;

/**
 * `routes` maps "GET /api/x" to a value or a function of the request body (and the
 * path, query string included); the
 * function may return a promise, to answer slowly like a real network. Unknown
 * calls get a 404.
 */
export function fakeBackend(routes: Record<string, unknown | Handler>) {
  const calls: { method: string; path: string; body: unknown }[] = [];
  const fetch = vi.fn(async (path: string, init: RequestInit = {}) => {
    const method = init.method ?? "GET";
    const body = init.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ method, path, body });
    // An exact match first, then the path without its query string.
    const key = `${method} ${path}` in routes ? `${method} ${path}` : `${method} ${path.split("?")[0]}`;
    if (!(key in routes)) return new Response(JSON.stringify({ detail: `no fake for ${key}` }), { status: 404 });
    const value = routes[key];
    const out = await (typeof value === "function" ? (value as Handler)(body, path) : value);
    return new Response(JSON.stringify(out), { status: 200 });
  });
  vi.stubGlobal("fetch", fetch);
  return { calls };
}

export function renderPage(element: ReactNode, { path, url }: { path: string; url: string }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, refetchInterval: false } } });
  // Routes: the page under test, and somewhere else to navigate to.
  const pageRouter = createMemoryRouter(
    [
      {
        path,
        element: (
          <ToastProvider>
            {element}
            <Link to="/elsewhere">Go elsewhere</Link>
          </ToastProvider>
        ),
      },
      { path: "/elsewhere", element: <h1>Elsewhere</h1> },
      { path: "*", element: <h1>Elsewhere</h1> },
    ],
    { initialEntries: [url] },
  );
  return {
    router: pageRouter,
    ...render(
      <QueryClientProvider client={client}>
        <RouterProvider router={pageRouter} />
      </QueryClientProvider>,
    ),
  };
}
