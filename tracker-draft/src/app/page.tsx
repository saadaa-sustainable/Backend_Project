"use client";

import { useCallback, useEffect, useState } from "react";
import { parseDate } from "@internationalized/date";
import { RiCoinsLine, RiFundsLine, RiPercentLine, RiRefreshLine, RiShoppingBasketLine, RiUserAddLine, RiGroupLine, RiLineChartLine, RiPriceTag3Line } from "@remixicon/react";

import { StatCards, type Stat } from "@/components/application/dashboard/stat-cards";
import { Chip } from "@/components/base/badges/chip";
import { StatusDot } from "@/components/base/badges/status-dot";
import { Button } from "@/components/base/buttons/button";
import { DatePicker } from "@/components/base/date-picker/date-picker";
import { Meter } from "@/components/base/meter/meter";
import { SegmentedControl, SegmentedControlItem } from "@/components/base/segmented-control/segmented-control";
import { Select, SelectItem } from "@/components/base/select/select";
import { Skeleton } from "@/components/base/skeleton/skeleton";
import { Table, TableBody, TableCell, TableColumn, TableHeader, TableRow } from "@/components/base/table/table";
import { HourlyChartCard } from "@/components/tracker/hourly-chart-card";

/** The fields of the tracker API this page reads; the API returns many more. */
type Bucket = {
  hour_of_day?: number; sessions: number; orders: number; revenue: number; spend: number | null;
  meta_spend: number | null; google_spend: number | null; kwikchat_spend: number | null;
  mer: number | null; aov: number | null; conversion_rate: number | null; new_customers: number | null; cac: number | null;
};
type Tracker = {
  rows: Bucket[]; compare_rows: Bucket[]; today: Bucket & { day: string; hours: number };
  compare: (Bucket & { day: string }) | null; sources: { source: string; sessions: number; share: number }[];
  latest_hour: number | null; fetched_at: string | null; first_day: string | null; last_day: string | null;
};

const inr = (v: number) => `₹${Math.round(v).toLocaleString("en-IN")}`;
const num = (v: number) => Math.round(v).toLocaleString("en-IN");
const pct = (v: number) => `${(v * 100).toFixed(2)}%`;
const x2 = (v: number) => `${v.toFixed(2)}x`;
const hh = (h: number) => `${String(h).padStart(2, "0")}:00`;
const nice = (iso: string) => new Date(iso + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short" });
const shift = (iso: string, days: number) => parseDate(iso).add({ days }).toString();

const METRICS = {
  revenue: { label: "Sales", format: inr, icon: RiCoinsLine },
  orders: { label: "Orders", format: num, icon: RiShoppingBasketLine },
  sessions: { label: "Sessions", format: num, icon: RiGroupLine },
  spend: { label: "Spend", format: inr, icon: RiFundsLine },
} as const;
type MetricKey = keyof typeof METRICS;

/** The change against the comparison, and whether it is good news. */
function delta(now: number | null, then: number | null | undefined, goodWhen: "up" | "down" | "none" = "up"): Pick<Stat, "delta" | "deltaColor"> {
  if (now === null || !then) return { delta: "no comparison", deltaColor: "neutral" };
  const change = ((now - then) / then) * 100;
  const good = goodWhen === "none" || Math.abs(change) < 0.05 ? null : (change > 0) === (goodWhen === "up");
  return { delta: `${change > 0 ? "+" : ""}${change.toFixed(1)}%`, deltaColor: good === null ? "neutral" : good ? "lime" : "rose" };
}

export default function TrackerDraft() {
  const [data, setData] = useState<Tracker | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [day, setDay] = useState<string | null>(null); // null = today, as the API decides
  const [cmp, setCmp] = useState<"prev" | "week" | "none">("prev");
  const [metric, setMetric] = useState<MetricKey>("revenue");
  const [tick, setTick] = useState(0);

  const load = useCallback(() => {
    const qs = new URLSearchParams();
    if (day) qs.set("day", day);
    if (cmp === "none") qs.set("compare", "false");
    if (cmp === "week" && (day ?? data?.today.day)) qs.set("compare_to", shift((day ?? data?.today.day) as string, -7));
    setLoading(true);
    fetch(`/api/tracker/hourly-tracker?${qs}`)
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`The tracker API answered ${r.status}`))))
      .then((d: Tracker) => { setData(d); setError(null); })
      .catch((e: Error) => setError(e.message))
      .finally(() => setLoading(false));
    // `data` is read only for the day it resolved to; refetching on it would loop.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [day, cmp, tick]);
  useEffect(load, [load]);

  if (error && !data) {
    return (
      <main className="mx-auto flex w-full max-w-[1400px] flex-col gap-4 p-6">
        <h1 className="text-title-2-medium text-text-primary">Hourly Tracker</h1>
        <p className="text-body-regular text-text-error-primary">Could not load the tracker: {error}. Is the API running on port 8002?</p>
        <div><Button variant="secondary" size="small" leadingIcon={RiRefreshLine} onClick={() => setTick((t) => t + 1)}>Try again</Button></div>
      </main>
    );
  }

  const t = data?.today, c = data?.compare ?? null;
  const rows = data?.rows ?? [];
  const cmpByHour = new Map((data?.compare_rows ?? []).map((r) => [r.hour_of_day, r]));
  const labels = rows.map((r) => hh(r.hour_of_day ?? 0));
  const series = (pick: (r: Bucket) => number | null) => rows.map((r) => pick(r) ?? 0);
  const cmpLabel = c ? nice(c.day) : null;

  const stat = (label: string, icon: Stat["icon"], value: number | null | undefined, format: (v: number) => string,
                then: number | null | undefined, pick: (r: Bucket) => number | null, goodWhen: "up" | "down" | "none" = "up"): Stat => ({
    icon, label, value: value == null ? "—" : format(value), ...delta(value ?? null, then, goodWhen),
    series: series(pick), seriesLabels: labels, format,
  });
  const top: Stat[] = t ? [
    stat("Total sales", RiCoinsLine, t.revenue, inr, c?.revenue, (r) => r.revenue),
    stat("Orders", RiShoppingBasketLine, t.orders, num, c?.orders, (r) => r.orders),
    stat("Spend", RiFundsLine, t.spend, inr, c?.spend, (r) => r.spend, "none"),
    stat("Conversion rate", RiPercentLine, t.conversion_rate, pct, c?.conversion_rate, (r) => r.conversion_rate),
  ] : [];
  const second: Stat[] = t ? [
    stat("MER", RiLineChartLine, t.mer, x2, c?.mer, (r) => r.mer),
    stat("AOV", RiPriceTag3Line, t.aov, inr, c?.aov, (r) => r.aov),
    stat("Sessions", RiGroupLine, t.sessions, num, c?.sessions, (r) => r.sessions),
    stat("New customers", RiUserAddLine, t.new_customers, num, c?.new_customers, (r) => r.new_customers),
  ] : [];

  // All 24 hours on the axis, so the comparison day's evening is visible ahead of now.
  const chart = Array.from({ length: 24 }, (_, h) => {
    const now = rows.find((r) => r.hour_of_day === h), then = cmpByHour.get(h);
    return { label: hh(h), current: now ? (now[metric] ?? 0) : null, previous: then ? (then[metric] ?? 0) : null };
  });
  const spendParts = t ? [["Meta", t.meta_spend], ["Google", t.google_spend], ["Kwikchat", t.kwikchat_spend]] as const : [];

  return (
    <main className="mx-auto flex w-full max-w-[1400px] flex-col gap-6 p-6">
      <header className="flex flex-wrap items-center justify-between gap-4">
        <div className="flex flex-col gap-1">
          <h1 className="text-title-2-medium text-text-primary">Hourly Tracker</h1>
          <p className="flex items-center gap-2 text-body-regular text-text-secondary">
            <StatusDot color="green" />
            {t ? `${nice(t.day)} · ${t.hours} hours in · latest hour ${hh(data?.latest_hour ?? 0)} IST` : "Loading the day…"}
            <Chip variant="subtle" color="blue">BoardUI draft</Chip>
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <DatePicker
            aria-label="Day"
            value={parseDate(day ?? t?.day ?? new Date().toISOString().slice(0, 10))}
            minValue={data?.first_day ? parseDate(data.first_day) : undefined}
            maxValue={data?.last_day ? parseDate(data.last_day) : undefined}
            onChange={(v) => v && setDay(v.toString())}
          />
          <Select aria-label="Compare with" size="sm" selectedKey={cmp} onSelectionChange={(k) => setCmp(k as typeof cmp)}>
            <SelectItem id="prev">vs previous day</SelectItem>
            <SelectItem id="week">vs same day last week</SelectItem>
            <SelectItem id="none">No comparison</SelectItem>
          </Select>
          <Button variant="secondary" size="small" leadingIcon={RiRefreshLine} disabled={loading} onClick={() => setTick((n) => n + 1)}>
            {loading ? "Refreshing…" : "Refresh"}
          </Button>
        </div>
      </header>

      <Skeleton isLoaded={!!t} className="min-h-[150px] rounded-2xl">
        <StatCards variant="sparkline" stats={top} />
      </Skeleton>
      <Skeleton isLoaded={!!t} className="min-h-[150px] rounded-2xl">
        <StatCards variant="sparkline" chart="bars" stats={second} />
      </Skeleton>

      <div className="grid gap-4 lg:grid-cols-3">
        <HourlyChartCard
          className="lg:col-span-2"
          title={METRICS[metric].label}
          data={chart}
          format={METRICS[metric].format}
          compareLabel={cmpLabel}
          controls={
            <SegmentedControl aria-label="Metric" selectedKeys={new Set([metric])}
                              onSelectionChange={(keys) => { const k = [...keys][0]; if (k) setMetric(k as MetricKey); }}>
              {(Object.keys(METRICS) as MetricKey[]).map((k) => (
                <SegmentedControlItem key={k} id={k}>{METRICS[k].label}</SegmentedControlItem>
              ))}
            </SegmentedControl>
          }
        />
        <section className="flex min-w-0 flex-col gap-5 rounded-2xl bg-background-secondary-default p-4">
          <div className="flex flex-col gap-3">
            <p className="text-body-medium text-text-secondary">Where the spend went</p>
            {spendParts.map(([name, v]) => (
              <Meter key={name} label={name} size="sm" value={t?.spend ? ((v ?? 0) / t.spend) * 100 : 0}
                     valueLabel={`${inr(v ?? 0)} · ${t?.spend ? (((v ?? 0) / t.spend) * 100).toFixed(0) : 0}%`} />
            ))}
          </div>
          <div className="flex flex-col gap-3">
            <p className="text-body-medium text-text-secondary">Where the sessions came from</p>
            {(data?.sources ?? []).slice(0, 5).map((s) => (
              <Meter key={s.source} label={s.source} size="sm" value={s.share * 100}
                     valueLabel={`${num(s.sessions)} · ${(s.share * 100).toFixed(1)}%`} />
            ))}
          </div>
        </section>
      </div>

      <section className="flex flex-col gap-3">
        <h2 className="text-headline-medium text-text-primary">Hour by hour</h2>
        <Table aria-label="The day hour by hour, newest first" size="sm">
          <TableHeader>
            <TableColumn isRowHeader>Hour (IST)</TableColumn>
            <TableColumn>Sessions</TableColumn>
            <TableColumn>Orders</TableColumn>
            <TableColumn>Sales</TableColumn>
            <TableColumn>{cmpLabel ? `Sales vs ${cmpLabel}` : "Sales vs comparison"}</TableColumn>
            <TableColumn>Spend</TableColumn>
            <TableColumn>MER</TableColumn>
            <TableColumn>Conversion</TableColumn>
            <TableColumn>AOV</TableColumn>
          </TableHeader>
          <TableBody>
            {[...rows].reverse().map((r) => {
              const d = delta(r.revenue, cmpByHour.get(r.hour_of_day)?.revenue);
              return (
                <TableRow key={r.hour_of_day}>
                  <TableCell className="tabular-nums">{hh(r.hour_of_day ?? 0)}{r.hour_of_day === data?.latest_hour ? " · latest" : ""}</TableCell>
                  <TableCell className="tabular-nums">{num(r.sessions)}</TableCell>
                  <TableCell className="tabular-nums">{num(r.orders)}</TableCell>
                  <TableCell className="tabular-nums">{inr(r.revenue)}</TableCell>
                  <TableCell><Chip variant="subtle" color={d.deltaColor}>{d.delta}</Chip></TableCell>
                  <TableCell className="tabular-nums">{r.spend == null ? "—" : inr(r.spend)}</TableCell>
                  <TableCell className="tabular-nums">{r.mer == null ? "—" : x2(r.mer)}</TableCell>
                  <TableCell className="tabular-nums">{r.conversion_rate == null ? "—" : pct(r.conversion_rate)}</TableCell>
                  <TableCell className="tabular-nums">{r.aov == null ? "—" : inr(r.aov)}</TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      </section>
    </main>
  );
}
