"use client";

import { useState } from "react";
import { RiCloseLine } from "@remixicon/react";
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Chip } from "@/components/base/badges/chip";
import { Button } from "@/components/base/buttons/button";
import type { Delta } from "@/lib/tracker";
import { cx } from "@/utils/cx";

export type Hero = {
  key: string; label: string; value: string; delta?: Delta; format: (v: number) => string;
  /** A short fact beside the figure, e.g. its share of a total. */
  note?: string;
  /** Text colour of the figure, e.g. by data source. */
  tone?: string;
  /** One line under the chart title saying what the figure is. */
  about: string;
  /** One point per hour of the day; null where the hour has not happened. */
  points: { label: string; now: number | null; then: number | null }[];
};

const BLUE = "var(--color-chart-6)";

/** The small box that follows the pointer: the hour, then its figure and what it measures. */
function Tip({ active, payload, label, hero, compareLabel }: { active?: boolean; payload?: { dataKey?: string; value?: number | null }[]; label?: string; hero: Hero; compareLabel?: string | null }) {
  if (!active || !payload?.length) return null;
  const at = (k: string) => payload.find((p) => p.dataKey === k)?.value;
  return (
    <div className="rounded-xl border border-border-table bg-background-full px-3 py-2 shadow-lg">
      <p className="text-body-medium text-text-primary">{label}</p>
      {at("now") != null && <p className="text-body-2-medium whitespace-nowrap text-text-secondary"><strong className="me-2 text-text-primary tabular-nums">{hero.format(at("now") as number)}</strong>{hero.label}</p>}
      {compareLabel && at("then") != null && <p className="text-body-2-medium whitespace-nowrap text-text-tertiary"><span className="me-2 tabular-nums">{hero.format(at("then") as number)}</span>{compareLabel}</p>}
    </div>
  );
}

/**
 * The headline strip. Pointing at a card opens that figure's chart in a panel
 * under the strip; clicking the card keeps it open until it is closed.
 */
export function HeroKpis({ heroes, period, compareLabel }: { heroes: Hero[]; period: string; compareLabel?: string | null }) {
  const [hover, setHover] = useState<string | null>(null);
  const [pinned, setPinned] = useState<string | null>(null);
  const open = heroes.find((h) => h.key === (hover ?? pinned));
  const noted = heroes.some((h) => h.note);

  return (
    <div className="relative" onMouseLeave={() => setHover(null)}>
      <div className={`grid grid-cols-2 overflow-hidden rounded-2xl border border-border-table md:grid-cols-3 ${heroes.length > 4 ? "2xl:grid-cols-6" : "xl:grid-cols-4"}`}>
        {heroes.map((h) => {
          const on = open?.key === h.key;
          return (
            <button key={h.key} type="button" aria-expanded={on} onMouseEnter={() => setHover(h.key)} onFocus={() => setHover(h.key)}
                    onClick={() => setPinned(pinned === h.key ? null : h.key)}
                    className={cx("-mb-px -me-px flex min-w-0 cursor-pointer flex-col gap-1 border-e border-b border-separator-border p-4 text-start outline-none focus-visible:ring-2 focus-visible:ring-border-focus focus-visible:ring-inset",
                                  on ? "bg-background-secondary-default shadow-[inset_0_-2px_0_var(--color-text-primary)]" : "bg-background-full")}>
              <span className="text-body-medium text-text-secondary underline decoration-dotted underline-offset-4">{h.label}</span>
              <span className="flex flex-wrap items-center gap-2">
                <span className={cx("text-title-1-medium whitespace-nowrap tabular-nums", h.tone ?? "text-text-primary")}>{h.value}</span>
                {h.delta && <Chip variant="bold" color={h.delta.color}>{h.delta.text}</Chip>}
              </span>
              {/* Kept on every card when any has one, so the charts stay level. */}
              {noted && <span className="h-5 text-body-2-medium whitespace-nowrap text-text-secondary tabular-nums">{h.note ?? ""}</span>}
              <span className="block h-12 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <LineChart data={h.points.filter((p) => p.now != null)} margin={{ top: 6, right: 6, bottom: 2, left: 6 }}>
                    <XAxis dataKey="label" hide />
                    <YAxis hide domain={["dataMin", "dataMax"]} />
                    <Tooltip content={<Tip hero={h} />} cursor={{ stroke: "var(--color-chart-cursor)", strokeDasharray: "3 3" }}
                             allowEscapeViewBox={{ x: false, y: true }} position={{ y: -64 }} wrapperStyle={{ zIndex: 30, outline: "none" }} />
                    <Line dataKey="now" stroke="var(--color-text-tertiary)" strokeWidth={2} dot={false} activeDot={{ r: 3 }} isAnimationActive={false} />
                  </LineChart>
                </ResponsiveContainer>
              </span>
            </button>
          );
        })}
      </div>

      {open && (
        <section role="region" aria-label={`${open.label} over the day`}
                 className="absolute inset-x-0 top-full z-20 mx-auto mt-2 flex max-w-[640px] flex-col gap-2 rounded-2xl border border-border-table bg-background-full p-4 shadow-xl">
          <div className="flex items-start justify-between gap-4">
            <div>
              <p className={cx("text-title-1-medium tabular-nums", open.tone ?? "text-text-primary")}>{open.value}</p>
              <p className="text-body-2-medium text-text-secondary">{period}</p>
            </div>
            <Button variant="ghost" size="small" iconOnly leadingIcon={RiCloseLine} aria-label="Close" onClick={() => { setPinned(null); setHover(null); }} />
          </div>
          <div>
            <h3 className="text-body-medium text-text-primary">{open.label} by hour</h3>
            <p className="text-body-2-medium text-text-secondary">{open.about}</p>
          </div>
          <div className="h-44 w-full">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={open.points} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}>
                <CartesianGrid vertical={false} stroke="var(--color-chart-track)" />
                <XAxis dataKey="label" tickLine={false} axisLine={false} interval={2} tick={{ fill: "var(--color-text-secondary)", fontSize: 12 }} />
                <YAxis tickLine={false} axisLine={false} width={72} tickFormatter={open.format} tick={{ fill: "var(--color-text-secondary)", fontSize: 12 }} />
                <Tooltip content={<Tip hero={open} compareLabel={compareLabel} />} cursor={{ stroke: "var(--color-chart-cursor)", strokeDasharray: "3 3" }} />
                {compareLabel && <Line dataKey="then" stroke="var(--color-chart-neutral)" strokeWidth={2} strokeDasharray="5 5" dot={false} isAnimationActive={false} />}
                <Line dataKey="now" stroke={BLUE} strokeWidth={2} isAnimationActive={false}
                      dot={{ r: 3, fill: "var(--color-background-full)", stroke: BLUE, strokeWidth: 2 }} activeDot={{ r: 5 }} />
              </LineChart>
            </ResponsiveContainer>
          </div>
          <p className="flex flex-wrap items-center justify-center gap-x-6 gap-y-1 text-body-2-medium text-text-secondary">
            <span className="flex items-center gap-2"><span className="size-2.5 rounded-full" style={{ background: BLUE }} />{open.label}</span>
            {compareLabel && <span className="flex items-center gap-2"><span className="h-0.5 w-4" style={{ background: "var(--color-chart-neutral)" }} />{compareLabel}</span>}
          </p>
        </section>
      )}
    </div>
  );
}
