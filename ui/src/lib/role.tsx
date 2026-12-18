/**
 * What the signed-in person may do in the console: the one place the UI asks.
 *
 * The backend decides and enforces the role (src/mcpgw/api/deps.py: every
 * change needs `current_editor`); this only keeps viewers from meeting
 * controls that would answer 403. Controls opt in with the `edits` prop on
 * `Button`, `ButtonLink` and `Switch` (components/ui/primitives.tsx), or sit
 * inside `<EditOnly>`. Outside a provider everyone may edit, as before roles.
 */
import { createContext, useContext, type ReactNode } from "react";

export type Role = "admin" | "viewer";

/** The tooltip on a control a viewer can't use. */
export const VIEWER_HINT = "Viewers can't change this";

const RoleContext = createContext<Role>("admin");

export function RoleProvider({ role, children }: { role: Role; children: ReactNode }) {
  return <RoleContext.Provider value={role}>{children}</RoleContext.Provider>;
}

export function useRole(): Role {
  return useContext(RoleContext);
}

/** Whether the signed-in person may change things. */
export function useCanEdit(): boolean {
  return useContext(RoleContext) === "admin";
}

/** Shows its children only to people who may change things; viewers see `fallback`. */
export function EditOnly({ children, fallback = null }: { children: ReactNode; fallback?: ReactNode }) {
  return <>{useCanEdit() ? children : fallback}</>;
}
