"use client";

import { useId, useState } from "react";
import { Area, ComposedChart, Line, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { Chip } from "@/components/base/badges/chip";
import { cx } from "@/utils/cx";

/**
 * The day hour by hour against the comparison day: BoardUI's Revenue Chart
 * Card recipe (filled area for now, dashed line for then, the headline
 * following the pointer) with the tracker's own units and wording.
 */
export type HourPoint = { label: string; current: number | null; previous: number | null };

export function HourlyChartCard({
  title,
  data,
  format,
  compareLabel,
  controls,
  className,
  tone = "text-text-primary",
}: {
  title: string;
  data: HourPoint[];
  format: (value: number) => string;
  /** What the dashed line is ("11 Dec"); null draws no comparison. */
  compareLabel: string | null;
  controls?: React.ReactNode;
  className?: string;
  /** Text colour of the headline figure, e.g. by data source. */
  tone?: string;
}) {
  const [active, setActive] = useState<number | null>(null);
  const gradientId = useId();
  const done = data.filter((p) => p.current !== null);
  const point = active !== null && active < data.length ? data[active] : null;
  // The total compares like with like: only the hours today has reached.
  const current = point ? point.current : done.reduce((s, p) => s + (p.current ?? 0), 0);
  const previous = point ? point.previous : done.reduce((s, p) => s + (p.previous ?? 0), 0);
  const change = current !== null && previous ? ((current - previous) / previous) * 100 : null;
  const yMax = Math.max(1, ...data.map((p) => Math.max(p.current ?? 0, p.previous ?? 0)));

  return (
    <section className={cx("flex h-[380px] min-w-0 flex-col gap-6 rounded-2xl bg-background-secondary-default px-4 pt-4 pb-3", className)}>
      <div className="flex w-full flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="flex min-w-0 flex-col gap-0.5">
          <p className="text-body-medium text-text-secondary">{point ? `${title} · ${point.label}` : `${title} · day so far`}</p>
          <div className="flex items-center gap-2">
            <p className={`text-title-1-medium whitespace-nowrap tabular-nums ${tone}`}>
              {current === null ? "—" : format(current)}
            </p>
            {compareLabel && change !== null && (
              <Chip variant="bold" color={change > 0 ? "lime" : change < 0 ? "rose" : "neutral"}>
                {`${change > 0 ? "+" : ""}${change.toFixed(1)}%`}
              </Chip>
            )}
          </div>
          {compareLabel && (
            <p className="text-body-2-medium text-text-tertiary tabular-nums">
              {previous === null ? "—" : format(previous)} on {compareLabel}{point ? "" : ", same hours"}
            </p>
          )}
        </div>
        <div className="flex shrink-0 flex-col items-end gap-3">
          {controls}
          <dl className="flex items-center gap-4 text-body-2-medium text-text-secondary">
            <div className="flex items-center gap-1.5">
              <span className="size-2 rounded-full bg-chart-2-active" aria-hidden />
              <dt>Selected day</dt>
            </div>
            {compareLabel && (
              <div className="flex items-center gap-1.5">
                <span className="size-2 rounded-full bg-chart-neutral" aria-hidden />
                <dt>{compareLabel}</dt>
              </div>
            )}
          </dl>
        </div>
      </div>

      <div className="min-h-0 w-full flex-1">
        <ResponsiveContainer width="100%" height="100%">
          <ComposedChart
            data={data}
            margin={{ top: 4, right: 6, bottom: 0, left: 0 }}
            onMouseMove={(state) => {
              const index = Number(state?.activeTooltipIndex);
              if (state?.isTooltipActive && Number.isFinite(index)) setActive(index);
            }}
            onMouseLeave={() => setActive(null)}
          >
            <defs>
              <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="var(--color-chart-2)" stopOpacity={0.35} />
                <stop offset="100%" stopColor="var(--color-chart-2)" stopOpacity={0} />
              </linearGradient>
            </defs>
            <YAxis width={64} domain={[0, yMax * 1.1]} tickCount={4} tickFormatter={format} tickLine={false} axisLine={false}
                   tick={{ fontSize: 12, fill: "var(--color-text-tertiary)" }} />
            <XAxis dataKey="label" tickLine={false} axisLine={false} tickMargin={12} interval={2}
                   tick={{ fontSize: 12, fill: "var(--color-text-tertiary)" }} />
            <Tooltip content={() => null} cursor={{ stroke: "var(--color-chart-cursor)", strokeWidth: 1, strokeDasharray: "4 4" }} />
            {compareLabel && (
              <Line type="monotone" dataKey="previous" stroke="var(--color-chart-neutral)" strokeWidth={2} strokeDasharray="5 5"
                    dot={false} activeDot={false} animationDuration={450} />
            )}
            <Area type="monotone" dataKey="current" stroke="none" fill={`url(#${gradientId})`} animationDuration={450} />
            <Line type="monotone" dataKey="current" stroke="var(--color-chart-2-active)" strokeWidth={2.5} dot={false}
                  activeDot={{ r: 4, fill: "var(--color-chart-2-active)", stroke: "var(--color-background-secondary-default)", strokeWidth: 2 }}
                  animationDuration={450} />
          </ComposedChart>
        </ResponsiveContainer>
      </div>
    </section>
  );
}
