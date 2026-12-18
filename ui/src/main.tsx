import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createBrowserRouter, RouterProvider } from "react-router-dom";
import "./index.css";
import { App } from "./App";
import { ApiError } from "./api/client";
import { ToastProvider } from "./components/ui/overlay";
import { applyTheme, storedTheme } from "./lib/theme";

applyTheme(storedTheme());

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      // Don't retry what the user must fix (401, 403, 404); retry network blips once.
      retry: (count, error) => !(error instanceof ApiError && error.status >= 400 && error.status < 500) && count < 1,
      refetchOnWindowFocus: true,
      staleTime: 2000,
    },
  },
});

// A data router, so pages can warn before unsaved edits are lost (useBlocker).
// Routing itself stays in <App>'s <Routes>.
const router = createBrowserRouter([
  {
    path: "*",
    element: (
      <ToastProvider>
        <App />
      </ToastProvider>
    ),
  },
]);

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  </StrictMode>,
);
