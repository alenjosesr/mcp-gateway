/**
 * The console's icons, drawn inline so their parts can move: a nav icon does
 * one small, meaningful motion when it is hovered or focused, and once when
 * its page becomes active (Overview's bars rise, the Settings gear turns).
 *
 * The motion is CSS only (index.css, "In-icon motion"): each part has a class,
 * and the keyframes run when an ancestor with `icon-host` is hovered or has
 * keyboard focus, or while the icon has `data-play`. Animations never block a
 * click, and they last 300–450 ms with an ease-out curve.
 *
 * With `prefers-reduced-motion: reduce` an icon renders without its motion
 * classes at all (and index.css stops any motion as a second guard), so state
 * changes are instant.
 */
import { useEffect, useRef, useState, useSyncExternalStore, type ReactNode } from "react";

const REDUCE = "(prefers-reduced-motion: reduce)";

function subscribe(onChange: () => void) {
  const mq = window.matchMedia?.(REDUCE);
  mq?.addEventListener?.("change", onChange);
  return () => mq?.removeEventListener?.("change", onChange);
}

/** Whether the person asked their system for less motion. Follows changes live. */
export function useReducedMotion(): boolean {
  return useSyncExternalStore(
    subscribe,
    () => !!window.matchMedia?.(REDUCE).matches,
    () => false,
  );
}

/*
 * Each icon on a 20 × 20 grid, 1.5 px strokes. Class names on the parts are
 * what the keyframes move; `pathLength={1}` lets a stroke draw itself in with
 * a dash offset from 1 to 0, whatever its real length.
 */
const ICONS = {
  overview: (
    <>
      <path d="M3 17h14" />
      <rect className="i-bar" x="4.25" y="10" width="2.5" height="5" rx=".6" />
      <rect className="i-bar" x="8.75" y="5" width="2.5" height="10" rx=".6" />
      <rect className="i-bar" x="13.25" y="8" width="2.5" height="7" rx=".6" />
    </>
  ),
  servers: (
    <>
      <rect x="3" y="3.5" width="14" height="5.5" rx="1.5" />
      <rect x="3" y="11" width="14" height="5.5" rx="1.5" />
      <circle className="i-light" cx="6.25" cy="6.25" r=".9" fill="currentColor" stroke="none" />
      <circle className="i-light" cx="6.25" cy="13.75" r=".9" fill="currentColor" stroke="none" />
      <path d="M10 6.25h4M10 13.75h4" opacity=".55" />
    </>
  ),
  approvals: (
    <>
      <rect x="3" y="3" width="14" height="14" rx="3" opacity=".55" />
      <path className="i-draw" pathLength={1} d="M6.5 10.2 8.9 12.6 13.6 7.6" />
    </>
  ),
  tools: <path className="i-turn" d="M12.5 3.5a3.5 3.5 0 0 0-4.4 4.4L3 13l2 2 5.1-5.1a3.5 3.5 0 0 0 4.4-4.4l-2 2-2-2z" />,
  apps: (
    <>
      <rect className="i-tile" x="3" y="3" width="6" height="6" rx="1.2" />
      <rect className="i-tile" x="11" y="3" width="6" height="6" rx="1.2" />
      <rect className="i-tile" x="11" y="11" width="6" height="6" rx="1.2" />
      <rect className="i-tile" x="3" y="11" width="6" height="6" rx="1.2" />
    </>
  ),
  signins: <path className="i-key" d="M7 11a3 3 0 1 1 2.8-4H17v3h-2v2h-2v-2H9.8A3 3 0 0 1 7 11z" />,
  activity: <path className="i-draw" pathLength={1} d="M2 10h3l2-5 3 10 2-5h6" />,
  try: <path className="i-nudge" d="M6.5 4.5 15.5 10l-9 5.5z" />,
  settings: (
    <g className="i-gear">
      <circle cx="10" cy="10" r="2.75" />
      <path d="M10 2.5v2.25M10 15.25v2.25M2.5 10h2.25M15.25 10h2.25M4.7 4.7l1.6 1.6M13.7 13.7l1.6 1.6M4.7 15.3l1.6-1.6M13.7 6.3l1.6-1.6" />
    </g>
  ),
  /* Row actions (the "⋯" menu). */
  more: (
    <>
      <circle className="i-dot" cx="5" cy="10" r="1.3" fill="currentColor" stroke="none" />
      <circle className="i-dot" cx="10" cy="10" r="1.3" fill="currentColor" stroke="none" />
      <circle className="i-dot" cx="15" cy="10" r="1.3" fill="currentColor" stroke="none" />
    </>
  ),
  open: (
    <>
      <path d="M9 4H5.5A1.5 1.5 0 0 0 4 5.5v9A1.5 1.5 0 0 0 5.5 16h9a1.5 1.5 0 0 0 1.5-1.5V11" />
      <path className="i-out" d="M11.5 4H16v4.5M16 4l-6.5 6.5" />
    </>
  ),
  test: <path className="i-draw" pathLength={1} d="M2 10h3l2-5 3 10 2-5h6" />,
  power: (
    <>
      <path d="M6.2 5.8a6 6 0 1 0 7.6 0" />
      <path className="i-draw" pathLength={1} d="M10 3v6.5" />
    </>
  ),
  trash: (
    <>
      <g className="i-lid">
        <path d="M3.5 5.5h13" />
        <path d="M8 5.5V4a1 1 0 0 1 1-1h2a1 1 0 0 1 1 1v1.5" />
      </g>
      <path d="M5 5.5 5.8 16a1.2 1.2 0 0 0 1.2 1.1h6a1.2 1.2 0 0 0 1.2-1.1L15 5.5M8.5 8.5v5.5M11.5 8.5v5.5" />
    </>
  ),
  continue: <path className="i-nudge" d="M4 10h11M11 6l4 4-4 4" />,
} satisfies Record<string, ReactNode>;

export type IconName = keyof typeof ICONS;

/**
 * One icon. `play`: run its motion once each time this turns true (a nav item
 * whose page just opened). `still`: never move (an icon that is only a label).
 */
export function Icon({ name, play, still, className = "size-[18px]" }: { name: IconName; play?: boolean; still?: boolean; className?: string }) {
  const reduced = useReducedMotion();
  const animate = !reduced && !still;
  const playing = usePlayOnce(!!play && animate);
  return (
    <svg
      viewBox="0 0 20 20"
      className={["icon flex-none", animate && `ia ia-${name}`, className].filter(Boolean).join(" ")}
      data-play={playing || undefined}
      data-icon={name}
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {ICONS[name]}
    </svg>
  );
}

/** True for one motion's length after `on` turns true; not on the first render, so a page load stays calm. */
function usePlayOnce(on: boolean): boolean {
  const [playing, setPlaying] = useState(false);
  const before = useRef(on);
  useEffect(() => {
    const was = before.current;
    before.current = on;
    if (!on || was) return;
    setPlaying(true);
    const t = window.setTimeout(() => setPlaying(false), 700);
    return () => window.clearTimeout(t);
  }, [on]);
  return playing;
}

/**
 * The theme switch's glyph: sun, moon and screen are all drawn, and the one
 * not chosen turns and shrinks away while the chosen one turns in.
 */
export function ThemeGlyph({ choice }: { choice: "system" | "dark" | "light" }) {
  const reduced = useReducedMotion();
  return (
    <svg
      viewBox="0 0 20 20"
      className={["theme-glyph size-[18px] flex-none", !reduced && "morph"].filter(Boolean).join(" ")}
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      aria-hidden="true"
    >
      <g data-glyph="dark" data-show={choice === "dark"}>
        <path d="M15.5 12.5A6.5 6.5 0 0 1 7.5 4.5a6.5 6.5 0 1 0 8 8z" />
      </g>
      <g data-glyph="light" data-show={choice === "light"}>
        <circle cx="10" cy="10" r="3.5" />
        <path className="rays" d="M10 2v2M10 16v2M2 10h2M16 10h2M4.3 4.3l1.4 1.4M14.3 14.3l1.4 1.4M4.3 15.7l1.4-1.4M14.3 5.7l1.4-1.4" />
      </g>
      <g data-glyph="system" data-show={choice === "system"}>
        <rect x="2.5" y="3.5" width="15" height="10" rx="1.5" />
        <path d="M7 17h6M10 13.5V17" />
      </g>
    </svg>
  );
}

/** A small padlock on a control a viewer can't use, so it reads as locked rather than broken. */
export function LockGlyph({ className = "size-3.5" }: { className?: string }) {
  return (
    <svg data-lock viewBox="0 0 16 16" className={`${className} flex-none`} fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" aria-hidden="true">
      <rect x="3.5" y="7" width="9" height="6.5" rx="1.5" />
      <path d="M5.5 7V5a2.5 2.5 0 0 1 5 0v2" />
    </svg>
  );
}
