// @vitest-environment jsdom
import { act, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import type { AuthState } from "./api/types";
import { App } from "./App";
import { ToastProvider } from "./components/ui/overlay";
import { fakeBackend } from "./test/render";

afterEach(() => vi.unstubAllGlobals());

const ADMIN: AuthState = { setup_needed: false, user: "admin", display_name: "admin", role: "admin", method: "password" };

it("keeps the console when a later check of the session fails", async () => {
  let down = false;
  fakeBackend({
    "GET /api/auth/state": () => {
      if (down) throw new Error("connection refused");
      return ADMIN;
    },
  });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, refetchInterval: false } } });
  const element = (
    <ToastProvider>
      <App />
    </ToastProvider>
  );
  const router = createMemoryRouter([{ path: "*", element }], { initialEntries: ["/settings"] });
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  expect(await screen.findByRole("complementary", { name: "Main" })).toBeTruthy();

  down = true;
  await act(() => client.refetchQueries({ queryKey: ["auth"] }));
  expect(client.getQueryState(["auth"])?.status).toBe("error");
  expect(screen.getByRole("complementary", { name: "Main" })).toBeTruthy();
  expect(screen.queryByText("Reaching the gateway didn't work.")).toBeNull();
});
