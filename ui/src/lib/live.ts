import { useEffect, useState } from "react";

/** Live pages refresh by themselves every 5 seconds (ADR section 15). */
export const LIVE = 5000;

/** Re-render every `ms` so "3 s ago" and countdowns stay current. */
export function useNow(ms = 1000): number {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const t = window.setInterval(() => setNow(Date.now()), ms);
    return () => window.clearInterval(t);
  }, [ms]);
  return now;
}
