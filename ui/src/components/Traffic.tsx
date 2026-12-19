/**
 * Traffic of one server or one app: the Overview numbers and chart, narrowed by
 * the `server` or `app` filter of /api/activity/stats (ADR section 15).
 */
import { lazy, Suspense, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { get } from "../api/client";
import type { Stats } from "../api/types";
import { percent } from "../lib/format";
import { LIVE } from "../lib/live";
import { CallsLegend, WindowPicker, type Window } from "./Charts";
import { CountUp, ErrorBox } from "./ui/feedback";
import { cx, Skeleton } from "./ui/primitives";

const CallsChart = lazy(() => import("./CallsChart"));

export function Traffic({ filter }: { filter: { server: string } | { app: string } }) {
  const [window, setWindow] = useState<Window>("1h");
  const query = new URLSearchParams({ window, ...filter });
  const stats = useQuery({
    queryKey: ["stats", window, filter],
    queryFn: () => get<Stats>(`/api/activity/stats?${query}`),
    refetchInterval: LIVE,
  });
  const s = stats.data;
  const calls = `/activity?${new URLSearchParams(filter)}`;
  return (
    <section aria-labelledby="traffic">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h2 id="traffic" className="text-[18px] tracking-[-0.015em]">
          Traffic
        </h2>
        <WindowPicker value={window} onChange={setWindow} />
      </div>
      <ErrorBox error={stats.error} what="Loading the traffic" onRetry={() => stats.refetch()} className="mb-3" />
      {/* Wraps instead of squeezing, so a long number never pushes a phone page sideways. */}
      <dl className="mb-4 flex flex-wrap gap-x-8 gap-y-3">
        <Figure label="Calls" value={s?.calls} />
        <Figure
          label="Errors"
          value={s?.error_rate}
          format={percent}
          tone={s && s.error_rate > 0.05 ? "bad" : undefined}
          sub={s ? `${s.errors.toLocaleString()} failed` : undefined}
        />
        <Figure
          label="Slowest 5%"
          value={s?.p95_ms ?? undefined}
          empty={s && s.p95_ms === null ? "–" : undefined}
          format={(n) => `${Math.round(n).toLocaleString()} ms`}
        />
      </dl>
      {s ? (
        <Suspense fallback={<Skeleton className="h-[140px]" />}>
          <CallsChart stats={s} window={window} height={140} />
        </Suspense>
      ) : (
        <Skeleton className="h-[140px]" />
      )}
      <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
        <CallsLegend />
        <Link to={calls} className="text-[13px] text-muted underline-offset-2 hover:text-ink hover:underline">
          See the calls
        </Link>
      </div>
    </section>
  );
}

function Figure({
  label,
  value,
  format,
  sub,
  tone,
  empty,
}: {
  label: string;
  value: number | undefined;
  format?: (n: number) => string;
  sub?: string;
  tone?: "bad";
  empty?: string;
}) {
  const shown = empty ?? (value === undefined ? null : <CountUp value={value} format={format} />);
  return (
    <div>
      <dt className="text-[12.5px] text-muted">{label}</dt>
      <dd className={cx("font-display text-[24px] font-extrabold tracking-[-0.03em] tabular-nums", tone === "bad" ? "text-bad" : "text-ink")}>
        {shown === null ? <Skeleton className="mt-1 h-6 w-16" /> : <span>{shown}</span>}
        {sub && <span className="ml-1.5 font-sans text-[12.5px] font-normal tracking-normal text-faint">{sub}</span>}
      </dd>
    </div>
  );
}
