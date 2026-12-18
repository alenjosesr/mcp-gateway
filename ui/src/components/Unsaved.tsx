/**
 * Unsaved edits: a hint next to Save, and a warning before they are lost.
 *
 * Leaving the page inside the app (a link, Back) asks first, through React
 * Router's useBlocker. Closing or reloading the tab gets the browser's own
 * "Leave site?" question (beforeunload). Only one guard can be active per page,
 * so a page with several forms passes one combined `dirty`.
 */
import { useCallback, useEffect, useRef, type ReactNode } from "react";
import { useBlocker } from "react-router-dom";
import { ConfirmDialog } from "./ui/overlay";
import { Dot } from "./ui/primitives";

export function useUnsavedGuard(dirty: boolean): { dialog: ReactNode; allowLeave: () => void } {
  // A ref, so a save or delete that navigates right away isn't blocked by the
  // value from the last render.
  const blocking = useRef(dirty);
  blocking.current = dirty;
  const blocker = useBlocker(
    useCallback(
      ({ currentLocation, nextLocation }) =>
        blocking.current && (currentLocation.pathname !== nextLocation.pathname || currentLocation.search !== nextLocation.search),
      [],
    ),
  );

  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = ""; // older browsers need it set
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  // Saved meanwhile (or undone): nothing to warn about any more.
  useEffect(() => {
    if (blocker.state === "blocked" && !dirty) blocker.reset();
  }, [blocker, dirty]);

  const allowLeave = useCallback(() => {
    blocking.current = false;
  }, []);

  const dialog = (
    <ConfirmDialog
      open={blocker.state === "blocked"}
      onClose={() => blocker.reset?.()}
      onConfirm={() => blocker.proceed?.()}
      title="Leave without saving?"
      confirmLabel="Leave and discard"
    >
      <p>Your changes on this page aren't saved yet. If you leave now, they are lost.</p>
    </ConfirmDialog>
  );
  return { dialog, allowLeave };
}

/** "Unsaved changes", shown next to a Save button while there is something to save. */
export function UnsavedHint({ show }: { show: boolean }) {
  return (
    <span role="status" className="inline-flex items-center gap-1.5 text-[12.5px] text-warn">
      {show && (
        <>
          <Dot tone="warn" /> Unsaved changes
        </>
      )}
    </span>
  );
}
