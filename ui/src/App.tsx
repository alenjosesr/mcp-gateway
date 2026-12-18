import { useEffect } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Route, Routes, useLocation } from "react-router-dom";
import { api, onUnauthorized } from "./api/client";
import type { AuthState } from "./api/types";
import { Layout } from "./components/Layout";
import { ErrorBox } from "./components/ui/feedback";
import { Spinner } from "./components/ui/primitives";
import { LoginPage, SetupPage } from "./pages/Auth";
import { OverviewPage } from "./pages/Overview";
import { ServersPage } from "./pages/Servers";
import { AddServerPage } from "./pages/AddServer";
import { ServerDetailPage } from "./pages/ServerDetail";
import { ApprovalsPage } from "./pages/Approvals";
import { ToolsPage } from "./pages/Tools";
import { AppsPage } from "./pages/Apps";
import { NewAppPage } from "./pages/NewApp";
import { AppDetailPage } from "./pages/AppDetail";
import { SignInsPage } from "./pages/SignIns";
import { ActivityPage } from "./pages/Activity";
import { TryItPage } from "./pages/TryIt";
import { SettingsPage } from "./pages/Settings";
import { NotFoundPage } from "./pages/NotFound";

export function App() {
  const queryClient = useQueryClient();
  const location = useLocation();
  const auth = useQuery({
    queryKey: ["auth"],
    queryFn: () => api<AuthState>("/api/auth/state", { quiet401: true }),
    staleTime: 60_000,
  });

  // Any 401 from any page: the session ended, so show the login page.
  useEffect(
    () =>
      onUnauthorized(() => {
        queryClient.setQueryData<AuthState>(["auth"], (old) => ({ setup_needed: old?.setup_needed ?? false, user: null }));
      }),
    [queryClient],
  );

  if (auth.isPending) {
    return (
      <div className="grid min-h-screen place-items-center text-muted" role="status">
        <Spinner className="size-6" />
        <span className="visually-hidden">Loading</span>
      </div>
    );
  }
  if (auth.isError) {
    return (
      <div className="mx-auto max-w-lg p-10">
        <ErrorBox error={auth.error} what="Reaching the gateway" onRetry={() => auth.refetch()} />
      </div>
    );
  }
  const state = auth.data;
  if (state.setup_needed || (location.pathname === "/setup" && !state.user)) return <SetupPage setupNeeded={state.setup_needed} />;
  if (!state.user) return <LoginPage />;

  return (
    <Layout user={state.user}>
      <Routes>
        <Route path="/" element={<OverviewPage />} />
        <Route path="/setup" element={<OverviewPage />} />
        <Route path="/servers" element={<ServersPage />} />
        <Route path="/servers/new" element={<AddServerPage />} />
        <Route path="/servers/:name" element={<ServerDetailPage />} />
        <Route path="/approvals" element={<ApprovalsPage />} />
        <Route path="/tools" element={<ToolsPage />} />
        <Route path="/apps" element={<AppsPage />} />
        <Route path="/apps/new" element={<NewAppPage />} />
        <Route path="/apps/:name" element={<AppDetailPage />} />
        <Route path="/sign-ins" element={<SignInsPage />} />
        <Route path="/activity" element={<ActivityPage />} />
        <Route path="/try" element={<TryItPage />} />
        <Route path="/settings" element={<SettingsPage />} />
        <Route path="*" element={<NotFoundPage />} />
      </Routes>
    </Layout>
  );
}
