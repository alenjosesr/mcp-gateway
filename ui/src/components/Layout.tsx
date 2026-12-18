import { useEffect, useRef, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { NavLink, useLocation, useNavigate } from "react-router-dom";
import { get, post } from "../api/client";
import type { Approval, AuthState } from "../api/types";
import { useTheme, type ThemeChoice } from "../lib/theme";
import { cx } from "./ui/primitives";
import { LIVE } from "../lib/live";

const icons: Record<string, ReactNode> = {
  overview: <path d="M3 13h6V3H3zM11 17h6V9h-6zM3 17h6v-2H3zM11 7h6V3h-6z" />,
  servers: <path d="M3 4h14v4H3zM3 12h14v4H3zM6 6h.01M6 14h.01" />,
  approvals: <path d="M4 10.5 8 14l8-9M3 3h7" />,
  tools: <path d="M12.5 3.5a3.5 3.5 0 0 0-4.4 4.4L3 13l2 2 5.1-5.1a3.5 3.5 0 0 0 4.4-4.4l-2 2-2-2z" />,
  apps: <path d="M3 3h6v6H3zM11 3h6v6h-6zM3 11h6v6H3zM11 11h6v6h-6z" />,
  signins: <path d="M7 11a3 3 0 1 1 2.8-4H17v3h-2v2h-2v-2H9.8A3 3 0 0 1 7 11z" />,
  activity: <path d="M2 10h3l2-5 3 10 2-5h6" />,
  try: <path d="M6 4l10 6-10 6z" />,
  settings: <path d="M10 13a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM10 2v2M10 16v2M2 10h2M16 10h2M4.2 4.2l1.4 1.4M14.4 14.4l1.4 1.4M4.2 15.8l1.4-1.4M14.4 5.6l1.4-1.4" />,
};

function Icon({ name }: { name: string }) {
  return (
    <svg viewBox="0 0 20 20" className="size-[18px] flex-none" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {icons[name]}
    </svg>
  );
}

const NAV = [
  { to: "/", label: "Overview", icon: "overview", end: true },
  { to: "/servers", label: "Servers", icon: "servers" },
  { to: "/approvals", label: "Approvals", icon: "approvals" },
  { to: "/tools", label: "Tools", icon: "tools" },
  { to: "/apps", label: "Apps", icon: "apps" },
  { to: "/sign-ins", label: "Sign-ins", icon: "signins" },
  { to: "/activity", label: "Activity", icon: "activity" },
  { to: "/try", label: "Try it", icon: "try" },
  { to: "/settings", label: "Settings", icon: "settings" },
];

const THEME_NEXT: Record<ThemeChoice, ThemeChoice> = { system: "dark", dark: "light", light: "system" };
const THEME_LABEL: Record<ThemeChoice, string> = { system: "Theme: system", dark: "Theme: dark", light: "Theme: light" };

export function Layout({ user, children }: { user: string; children: ReactNode }) {
  const [theme, setTheme] = useTheme();
  const location = useLocation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const main = useRef<HTMLElement>(null);
  const approvals = useQuery({ queryKey: ["approvals"], queryFn: () => get<Approval[]>("/api/approvals"), refetchInterval: LIVE });
  const pending = approvals.data?.length ?? 0;

  // Move focus to the page heading after navigation, so keyboard and screen reader users land on the new page.
  const first = useRef(true);
  useEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    const h1 = main.current?.querySelector("h1");
    if (h1) {
      h1.setAttribute("tabindex", "-1");
      h1.focus({ preventScroll: true });
    }
    window.scrollTo({ top: 0 });
  }, [location.pathname]);

  const logout = async () => {
    try {
      await post("/api/auth/logout");
    } finally {
      queryClient.clear();
      queryClient.setQueryData<AuthState>(["auth"], { setup_needed: false, user: null });
      navigate("/");
    }
  };

  return (
    <div className="relative min-h-screen">
      <div className="glow" aria-hidden="true">
        <span />
        <span />
        <span />
      </div>
      <a href="#main" className="skip-link">
        Skip to content
      </a>
      <div className="relative z-10 flex min-h-screen">
        <aside className="glass sticky top-3 m-3 flex h-[calc(100vh-1.5rem)] w-[228px] flex-none flex-col p-3" aria-label="Main">
          <div className="flex items-center gap-2.5 px-2 pb-5 pt-2">
            <Mark />
            <div className="leading-tight">
              <div className="font-display text-[17px] font-extrabold tracking-[-0.03em] text-ink">mcp-gateway</div>
              <div className="font-mono text-[11px] text-faint">registry + gateway</div>
            </div>
          </div>
          <nav aria-label="Pages" className="flex-1 overflow-y-auto">
            <ul className="grid gap-0.5">
              {NAV.map((item) => (
                <li key={item.to}>
                  <NavLink
                    to={item.to}
                    end={item.end}
                    className={({ isActive }) =>
                      cx(
                        "group relative flex items-center gap-3 rounded-lg px-3 py-2 text-[14px] transition-colors",
                        isActive ? "bg-accent-soft text-ink font-medium" : "text-muted hover:text-ink hover:bg-[var(--row-hover)]",
                      )
                    }
                  >
                    {({ isActive }) => (
                      <>
                        {isActive && <span className="absolute left-0 top-2 bottom-2 w-[3px] rounded-full bg-accent" aria-hidden="true" />}
                        <span className={isActive ? "text-accent-ink" : ""}>
                          <Icon name={item.icon} />
                        </span>
                        <span className="flex-1">{item.label}</span>
                        {item.icon === "approvals" && pending > 0 && (
                          <span className="rounded-full bg-accent px-1.5 text-[11px] font-semibold text-on-accent" aria-label={`${pending} waiting`}>
                            {pending}
                          </span>
                        )}
                      </>
                    )}
                  </NavLink>
                </li>
              ))}
            </ul>
          </nav>
          <div className="mt-3 grid gap-1 border-t border-rule pt-3">
            <button
              type="button"
              onClick={() => setTheme(THEME_NEXT[theme])}
              className="flex items-center gap-3 rounded-lg px-3 py-2 text-[13px] text-muted hover:text-ink hover:bg-[var(--row-hover)]"
              aria-label={`${THEME_LABEL[theme]}. Switch to ${THEME_NEXT[theme]}.`}
            >
              <ThemeIcon choice={theme} />
              {THEME_LABEL[theme]}
            </button>
            <div className="flex items-center justify-between gap-2 px-3 py-1.5 text-[13px]">
              <span className="min-w-0 truncate text-muted" title={`Signed in as ${user}`}>
                <span className="font-mono text-ink">{user}</span>
              </span>
              <button type="button" onClick={logout} className="whitespace-nowrap rounded px-1 text-muted underline-offset-2 hover:text-ink hover:underline">
                Log out
              </button>
            </div>
          </div>
        </aside>
        <main id="main" ref={main} className="min-w-0 flex-1 px-8 py-8 xl:px-12">
          <div key={location.pathname} className="page-enter mx-auto max-w-[1240px]">
            {children}
          </div>
        </main>
      </div>
    </div>
  );
}

function Mark() {
  return (
    // The repository logo (docs/images/logo.svg), also used as the favicon.
    <img src="/favicon.svg" className="size-9 flex-none" alt="" />
  );
}

function ThemeIcon({ choice }: { choice: ThemeChoice }) {
  return (
    <svg viewBox="0 0 20 20" className="size-[18px]" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
      {choice === "dark" && <path d="M15.5 12.5A6.5 6.5 0 0 1 7.5 4.5a6.5 6.5 0 1 0 8 8z" />}
      {choice === "light" && (
        <>
          <circle cx="10" cy="10" r="3.5" />
          <path d="M10 2v2M10 16v2M2 10h2M16 10h2M4.3 4.3l1.4 1.4M14.3 14.3l1.4 1.4M4.3 15.7l1.4-1.4M14.3 5.7l1.4-1.4" />
        </>
      )}
      {choice === "system" && (
        <>
          <rect x="2.5" y="3.5" width="15" height="10" rx="1.5" />
          <path d="M7 17h6M10 13.5V17" />
        </>
      )}
    </svg>
  );
}
