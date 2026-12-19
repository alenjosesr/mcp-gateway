/** The calls chart (Recharts), loaded on demand so the first page stays light. */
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

/** `height` in pixels: the server and app pages use a smaller chart than Overview. */
export default function CallsChart({ stats, window, height = 200 }: { stats: Stats; window: Window; height?: number }) {
  const data = fill(stats.series, window);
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
      <div style={{ height }} aria-hidden="true">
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
            <XAxis dataKey="t" tickFormatter={fmt} stroke="var(--faint)" tick={{ fontSize: 11, fill: "var(--muted)" }} tickLine={false} axisLine={false} minTickGap={40} />
            <YAxis allowDecimals={false} stroke="var(--faint)" tick={{ fontSize: 11, fill: "var(--muted)" }} tickLine={false} axisLine={false} width={44} />
            <Tooltip
              labelFormatter={(t) => fmt(Number(t))}
              contentStyle={{ background: "var(--glass-strong)", border: "1px solid var(--rule)", borderRadius: 10, color: "var(--ink)", fontSize: 12 }}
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

