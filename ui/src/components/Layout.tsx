import { useEffect, useRef, useState, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { NavLink, useLocation, useNavigate } from "react-router-dom";
import { get, loggedOut, post } from "../api/client";
import type { AuthState, LogoutOut } from "../api/types";
import { useTheme, type ThemeChoice } from "../lib/theme";
import { Drawer } from "./ui/overlay";
import { cx } from "./ui/primitives";
import { Icon, ThemeGlyph, type IconName } from "./ui/icons";
import { LIVE } from "../lib/live";

const NAV: { to: string; label: string; icon: IconName; end?: boolean }[] = [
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

export function Layout({ auth, children }: { auth: AuthState; children: ReactNode }) {
  const [theme, setTheme] = useTheme();
  const location = useLocation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const main = useRef<HTMLElement>(null);
  // Just the count: the full list costs the server a few queries per waiting tool, every few seconds, on every tab.
  // Under ["approvals", …], so invalidating ["approvals"] after a decision refreshes it too.
  const approvals = useQuery({ queryKey: ["approvals", "count"], queryFn: () => get<{ pending: number }>("/api/approvals/count"), refetchInterval: LIVE });
  const pending = approvals.data?.pending ?? 0;
  // Below lg the sidebar is a menu in a drawer, opened from the top bar.
  const [menuOpen, setMenuOpen] = useState(false);

  // Move focus to the page heading after navigation, so keyboard and screen reader users land on the new page.
  const first = useRef(true);
  useEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    setMenuOpen(false); // e.g. Back while the menu is open
    // After the drawer (if open) has closed and handed focus back to its opener.
    const frame = requestAnimationFrame(() => {
      const h1 = main.current?.querySelector("h1");
      if (h1) {
        h1.setAttribute("tabindex", "-1");
        h1.focus({ preventScroll: true });
      }
    });
    window.scrollTo({ top: 0 });
    return () => cancelAnimationFrame(frame);
  }, [location.pathname]);

  const logout = async () => {
    let out: LogoutOut | null = null;
    try {
      out = await post<LogoutOut>("/api/auth/logout");
    } finally {
      queryClient.clear();
      queryClient.setQueryData<AuthState>(["auth"], loggedOut(auth));
      // A company login: end the session at the login too, which sends the browser back to /login.
      if (out?.logout_url) window.location.assign(out.logout_url);
      else navigate("/");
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
      <div className="relative z-10 flex min-h-screen flex-col lg:flex-row">
        {/* Narrow screens: a slim top bar with the logo and the menu button. */}
        <header className="glass glass-strong sticky top-2 z-30 mx-3 mt-3 flex items-center justify-between gap-3 py-2 pl-3 pr-2 lg:hidden">
          <Brand compact />
          <button
            type="button"
            onClick={() => setMenuOpen(true)}
            aria-label={pending > 0 ? `Open menu, ${pending} approvals waiting` : "Open menu"}
            aria-expanded={menuOpen}
            aria-haspopup="dialog"
            className="relative grid size-10 place-items-center rounded-lg text-ink hover:bg-[var(--row-hover)]"
          >
            <svg viewBox="0 0 20 20" className="size-5" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" aria-hidden="true">
              <path d="M3 5.5h14M3 10h14M3 14.5h14" />
            </svg>
            {pending > 0 && <span className="absolute right-1.5 top-1.5 size-2 rounded-full bg-accent" aria-hidden="true" />}
          </button>
        </header>
        <aside className="glass sticky top-3 m-3 hidden h-[calc(100vh-1.5rem)] w-[228px] flex-none flex-col p-3 lg:flex" aria-label="Main">
          <Brand />
          <Sidebar pending={pending} auth={auth} theme={theme} setTheme={setTheme} logout={logout} />
        </aside>
        <Drawer open={menuOpen} onClose={() => setMenuOpen(false)} label="Menu">
          <div className="flex items-start justify-between gap-2">
            <Brand />
            <button
              type="button"
              onClick={() => setMenuOpen(false)}
              aria-label="Close menu"
              className="grid size-10 flex-none place-items-center rounded-lg text-muted hover:bg-[var(--row-hover)] hover:text-ink"
            >
              <svg viewBox="0 0 20 20" className="size-5" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" aria-hidden="true">
                <path d="M5 5l10 10M15 5 5 15" />
              </svg>
            </button>
          </div>
          <Sidebar pending={pending} auth={auth} theme={theme} setTheme={setTheme} logout={logout} onNavigate={() => setMenuOpen(false)} />
        </Drawer>
        <main id="main" ref={main} className="min-w-0 flex-1 px-4 py-6 sm:px-6 lg:px-8 lg:py-8 xl:px-12">
          <div key={location.pathname} className="page-enter mx-auto max-w-[1240px]">
            {children}
          </div>
        </main>
      </div>
    </div>
  );
}

/** The logo and name; `compact` for the top bar on narrow screens. */
function Brand({ compact }: { compact?: boolean }) {
  return (
    <div className={cx("flex items-center gap-2.5", compact ? "" : "px-2 pb-5 pt-2")}>
      <Mark small={compact} />
      <div className="leading-tight">
        <div className="font-display text-[17px] font-extrabold tracking-[-0.03em] text-ink">mcp-gateway</div>
        {!compact && <div className="font-mono text-[11px] text-faint">registry + gateway</div>}
      </div>
    </div>
  );
}

/** The page list, theme switch and user: in the sidebar on wide screens, in the drawer on narrow ones. */
function Sidebar({
  pending,
  auth,
  theme,
  setTheme,
  logout,
  onNavigate,
}: {
  pending: number;
  auth: AuthState;
  theme: ThemeChoice;
  setTheme: (t: ThemeChoice) => void;
  logout: () => void;
  onNavigate?: () => void;
}) {
  return (
    <>
      <nav aria-label="Pages" className="flex-1 overflow-y-auto">
        <ul className="grid gap-0.5">
          {NAV.map((item) => (
            <li key={item.to}>
              <NavLink
                to={item.to}
                end={item.end}
                onClick={onNavigate}
                className={({ isActive }) =>
                  cx(
                    "icon-host group relative flex items-center gap-3 rounded-lg px-3 py-2 text-[14px] transition-colors",
                    isActive ? "bg-accent-soft text-ink font-medium" : "text-muted hover:text-ink hover:bg-[var(--row-hover)]",
                  )
                }
              >
                {({ isActive }) => (
                  <>
                    {isActive && <span className="absolute left-0 top-2 bottom-2 w-[3px] rounded-full bg-accent" aria-hidden="true" />}
                    <span className={isActive ? "text-accent-ink" : ""}>
                      <Icon name={item.icon} play={isActive} />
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
          <ThemeGlyph choice={theme} />
          {THEME_LABEL[theme]}
        </button>
        <div className="flex items-center justify-between gap-2 px-3 py-1.5 text-[13px]">
          <Who auth={auth} />
          <button type="button" onClick={logout} className="whitespace-nowrap rounded px-1 text-muted underline-offset-2 hover:text-ink hover:underline">
            Log out
          </button>
        </div>
      </div>
    </>
  );
}

/** The signed-in person's name and role. The local admin is labelled as such. */
function Who({ auth }: { auth: AuthState }) {
  const local = auth.method !== "oidc";
  const name = local ? auth.user : (auth.display_name ?? auth.user);
  const role = auth.role === "viewer" ? "Viewer" : "Admin";
  const how = local ? "local admin" : `${role.toLowerCase()}, company login`;
  return (
    <span className="grid min-w-0 leading-tight" title={`Signed in as ${auth.user} (${how})`}>
      <span className={cx("truncate text-ink", local && "font-mono")}>{name}</span>
      <span className="truncate text-[11.5px] text-faint">{local ? "Local admin" : role}</span>
    </span>
  );
}

function Mark({ small }: { small?: boolean }) {
  return (
    // The repository logo (docs/images/logo.svg), also used as the favicon.
    <img src="/favicon.svg" className={cx(small ? "size-8" : "size-9", "flex-none")} alt="" />
  );
}
