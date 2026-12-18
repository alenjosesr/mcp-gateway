/** The calls chart (Recharts), loaded on demand so the first page stays light. */
import { useEffect, useRef, useState } from "react";
import { Area, AreaChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { Stats } from "../api/types";
import { WINDOWS, type Window } from "./Charts";

/** Fill empty buckets so a quiet hour shows as zero, not as a missing line. */
function fill(series: Stats["series"], window: Window) {
  const step = window === "1h" ? 60_000 : 3_600_000;
  const span = window === "1h" ? 3_600_000 : window === "24h" ? 86_400_000 : 7 * 86_400_000;
  const end = Math.floor(Date.now() / step) * step;
  const byTime = new Map(series.map((p) => [Math.floor(new Date(p.t).getTime() / step) * step, p]));
  const out = [];
  for (let t = end - span + step; t <= end; t += step) {
    const p = byTime.get(t);
    out.push({ t, calls: p?.calls ?? 0, errors: p?.errors ?? 0 });
  }
  return out;
}

/**
 * `count` evenly spaced times that always include the first and the last.
 * Recharts drops ticks that collide, and on a phone that dropped the first
 * one, so the chart lost where it starts; picking the ticks here keeps both ends.
 */
export function edgeTicks(times: number[], count: number): number[] {
  if (times.length <= count) return times;
  return Array.from({ length: count }, (_, i) => times[Math.round((i * (times.length - 1)) / (count - 1))]);
}

/** How many time labels fit across the chart. */
const tickCount = (width: number) => (width < 480 ? 3 : width < 900 ? 4 : 6);

/** A time label; the first and last are aligned to the chart's edges so they aren't cut off. */
function TimeTick({ x, y, payload, ticks, fmt }: { x?: number; y?: number; payload?: { value: number }; ticks: number[]; fmt: (t: number) => string }) {
  if (!payload) return null;
  const i = ticks.indexOf(payload.value);
  const anchor = i === 0 ? "start" : i === ticks.length - 1 ? "end" : "middle";
  return (
    <text x={x} y={y} dy={12} textAnchor={anchor} fontSize={11} fill="var(--muted)">
      {fmt(payload.value)}
    </text>
  );
}

/** `height` in pixels: the server and app pages use a smaller chart than Overview. */
export default function CallsChart({ stats, window, height = 200 }: { stats: Stats; window: Window; height?: number }) {
  const data = fill(stats.series, window);
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const el = box.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  const ticks = edgeTicks(
    data.map((d) => d.t),
    tickCount(width || 1000),
  );
  const fmt = (t: number) => {
    const d = new Date(t);
    return window === "7d"
      ? d.toLocaleDateString(undefined, { weekday: "short", hour: "2-digit" })
      : d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  };
  return (
    <figure className="chart-reveal" key={window}>
      <figcaption className="visually-hidden">
        Calls and errors over the last {WINDOWS.find((w) => w.id === window)?.label}: {stats.calls} calls, {stats.errors} errors.
      </figcaption>
      <div ref={box} style={{ height }} aria-hidden="true">
        <ResponsiveContainer width="100%" height="100%">
          <AreaChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: -18 }}>
            <defs>
              <linearGradient id="g-calls" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="var(--accent)" stopOpacity={0.35} />
                <stop offset="100%" stopColor="var(--accent)" stopOpacity={0} />
              </linearGradient>
              <linearGradient id="g-errors" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="var(--bad)" stopOpacity={0.35} />
                <stop offset="100%" stopColor="var(--bad)" stopOpacity={0} />
              </linearGradient>
            </defs>
            <CartesianGrid stroke="var(--rule)" strokeDasharray="2 4" vertical={false} />
            <XAxis dataKey="t" ticks={ticks} interval={0} stroke="var(--faint)" tick={<TimeTick ticks={ticks} fmt={fmt} />} tickLine={false} axisLine={false} />
            <YAxis allowDecimals={false} stroke="var(--faint)" tick={{ fontSize: 11, fill: "var(--muted)" }} tickLine={false} axisLine={false} width={44} />
            <Tooltip
              labelFormatter={(t) => fmt(Number(t))}
              contentStyle={{ background: "var(--overlay)", backdropFilter: "blur(20px)", boxShadow: "var(--overlay-shadow)", border: "1px solid var(--rule)", borderRadius: 10, color: "var(--ink)", fontSize: 12 }}
              itemStyle={{ color: "var(--ink)" }}
            />
            <Area type="monotone" dataKey="calls" name="Calls" stroke="var(--accent)" strokeWidth={1.8} fill="url(#g-calls)" isAnimationActive={false} />
            <Area type="monotone" dataKey="errors" name="Errors" stroke="var(--bad)" strokeWidth={1.5} fill="url(#g-errors)" isAnimationActive={false} />
          </AreaChart>
        </ResponsiveContainer>
      </div>
    </figure>
  );
}

