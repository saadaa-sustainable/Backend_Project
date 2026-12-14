"use client";

import { useMemo, useState } from "react";
import { useTable, type ColumnDef, type SortingState } from "@tanstack/react-table";
import { Line, LineChart, CartesianGrid, XAxis, YAxis } from "recharts";
import { RefreshCwIcon } from "lucide-react";

import { Badge } from "@/components/reui/badge";
import { DataGrid, DataGridContainer, dataGridFeatures, type DataGridFeatures } from "@/components/reui/data-grid/data-grid";
import { DataGridColumnHeader } from "@/components/reui/data-grid/data-grid-column-header";
import { DataGridScrollArea } from "@/components/reui/data-grid/data-grid-scroll-area";
import { DataGridTable } from "@/components/reui/data-grid/data-grid-table";
import { Button } from "@/components/ui/button";
import { Card, CardAction, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { ChartContainer, ChartTooltip, ChartTooltipContent, type ChartConfig } from "@/components/ui/chart";
import { HoverCard, HoverCardContent, HoverCardTrigger } from "@/components/ui/hover-card";
import { Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty";
import { Skeleton } from "@/components/ui/skeleton";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { hh, nice, useApi, winQs, type Rec, type Win } from "@/lib/tracker";

const inr = (v: number) => `₹${Math.round(v).toLocaleString("en-IN")}`;
const num = (v: number) => Math.round(v).toLocaleString("en-IN");
const pct = (v: number) => `${(v * 100).toFixed(2)}%`;
const x2 = (v: number) => `${v.toFixed(2)}x`;
const money = (v: number) => `₹${v.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const share = (v: number) => `${(v * 100).toFixed(1)}%`;
const qty = (v: number) => v.toFixed(2);

/** `points` marks a rate, whose change is in percentage points. */
type Kind = [key: string, label: string, format: (v: number) => string, points?: boolean];
/** The live tracker's "Efficiency and traffic mix" tiles, in its order. */
const TILES: Kind[] = [
  ["cost_per_session", "Cost / session", money], ["revenue_per_session", "Rev / session", money], ["aov", "AOV", money],
  ["cost_per_paid_session", "Cost / paid session", money], ["revenue_per_paid_session", "Rev / paid session", money],
  ["amer", "AMER", x2], ["mer", "Blended ROAS (MER)", x2], ["cac", "CAC", inr], ["asp", "ASP", inr], ["qty_per_order", "Avg qty per order", qty],
  ["discount_rate", "Orders with a discount", share, true], ["conversion_rate", "Conversion rate", pct, true],
  ["conversion_rate_paid", "CR / paid", pct, true], ["conversion_rate_direct", "CR / direct", pct, true],
  ["pct_paid", "% paid sessions", share, true], ["pct_direct", "% direct sessions", share, true], ["ga4_arpu", "ARPU (GA4)", money],
];
/** The live tracker's hour-by-hour columns, in its order. */
const COLUMNS: Kind[] = [
  ["sessions", "Sessions", num], ["pct_paid", "% paid", share, true], ["pct_direct", "% direct", share, true],
  ["conversion_rate", "CR", pct, true], ["conversion_rate_paid", "CR / paid", pct, true], ["conversion_rate_direct", "CR / direct", pct, true],
  ["meta_impressions", "Impressions", num], ["spend", "Spend", inr], ["cost_per_session", "Cost / session", money], ["cost_per_paid_session", "Cost / paid sess", money],
  ["orders", "Orders", num], ["revenue", "Total sales", inr], ["aov", "AOV", money], ["revenue_per_session", "Rev / session", money],
  ["revenue_per_paid_session", "Rev / paid sess", money], ["amer", "AMER", x2], ["mer", "MER", x2], ["cac", "CAC", inr], ["asp", "ASP", inr],
  ["qty_per_order", "Qty / order", qty], ["discount_rate", "% discount", share, true], ["ga4_arpu", "ARPU (GA4)", money],
];
const HEROES: Kind[] = [["revenue", "Total sales", inr], ["sessions", "Sessions", num], ["spend", "Spend", inr], ["conversion_rate", "Conversion rate", pct, true]];
const ABOUT: Record<string, string> = {
  revenue: "Shopify's Total sales for each hour.", sessions: "Storefront sessions that started in each hour, from every source.",
  spend: "Meta, Google and Kwikchat ad spend in each hour.", conversion_rate: "Orders as a share of sessions, hour by hour.",
};
const CHART: Kind[] = [["revenue", "Sales", inr], ["orders", "Orders", num], ["sessions", "Sessions", num], ["spend", "Spend", inr]];

/** A figure read straight from a platform wears that platform's colour; a calculated one stays the text colour. */
const SOURCE: Record<string, string> = {
  sessions: "text-green-700 dark:text-green-400", orders: "text-green-700 dark:text-green-400", revenue: "text-green-700 dark:text-green-400",
  meta_impressions: "text-blue-600 dark:text-blue-400", meta_spend: "text-blue-600 dark:text-blue-400",
  google_spend: "text-yellow-600 dark:text-yellow-400", ga4_arpu: "text-yellow-600 dark:text-yellow-400",
};
const LEGEND = [["Shopify", "bg-green-700 dark:bg-green-400"], ["Meta", "bg-blue-600 dark:bg-blue-400"], ["Google", "bg-yellow-600 dark:bg-yellow-400"], ["Calculated", "bg-foreground"]];

/** A rise reads green and a fall red, whatever the metric: the live tracker's rule. */
function Change({ now, then, points }: { now?: number | null; then?: number | null; points?: boolean }) {
  if (now == null || then == null || (!points && !then)) return null;
  const v = points ? (now - then) * 100 : ((now - then) / then) * 100;
  const flat = Math.abs(v) < 0.005;
  return (
    <Badge size="sm" variant={flat ? "secondary" : v > 0 ? "success-light" : "destructive-light"} className="tabular-nums">
      {v > 0 ? "+" : ""}{v.toFixed(points ? 2 : 1)}{points ? " pp" : "%"}
    </Badge>
  );
}
const show = (v: number | null | undefined, f: (v: number) => string) => (v == null || !Number.isFinite(v) ? "—" : f(v));

const config = { now: { label: "Selected", color: "var(--primary)" }, then: { label: "Comparison", color: "var(--muted-foreground)" } } satisfies ChartConfig;

export function HourlySection({ win, onRefresh }: { win: Win; onRefresh: () => void }) {
  const { data, error, loading } = useApi<Rec>(`hourly-tracker${winQs(win, { range: true, cmp: true })}`, win.tick);
  const [metric, setMetric] = useState("revenue");
  const [sorting, setSorting] = useState<SortingState>([{ id: "hour", desc: true }]);

  const t: Rec | undefined = data?.today, c: Rec | null = data?.compare ?? null;
  const rows: Rec[] = useMemo(() => data?.rows ?? [], [data]);
  const then = useMemo(() => new Map<number, Rec>((data?.compare_rows ?? []).map((r: Rec) => [r.hour_of_day, r])), [data]);
  const byHour = (key: string) => Array.from({ length: 24 }, (_, h) => ({ hour: hh(h), now: rows.find((r) => r.hour_of_day === h)?.[key] ?? null, then: then.get(h)?.[key] ?? null }));

  const columns = useMemo<ColumnDef<DataGridFeatures, Rec>[]>(() => [
    { id: "hour", accessorFn: (r) => r.hour_of_day, header: ({ column }) => <DataGridColumnHeader title="Hour" column={column} />,
      cell: ({ row }) => <span className="font-medium tabular-nums">{row.original.day ? `${nice(row.original.day)} ` : ""}{hh(row.original.hour_of_day ?? 0)}</span>, size: 90 },
    ...COLUMNS.map(([key, label, format, points]): ColumnDef<DataGridFeatures, Rec> => ({
      id: key, accessorFn: (r) => r[key], size: 130,
      header: ({ column }) => <DataGridColumnHeader title={label} column={column} />,
      cell: ({ row }) => {
        const was = then.get(row.original.hour_of_day)?.[key];
        return (
          <div className="flex flex-col items-start gap-0.5 tabular-nums">
            <span className={SOURCE[key] ?? "text-foreground"}>{show(row.original[key], format)}</span>
            {was != null && <span className="text-xs text-muted-foreground">{show(was, format)}</span>}
            <Change now={row.original[key]} then={was} points={points} />
          </div>
        );
      },
    })),
  ], [then]);
  const table = useTable({
    features: dataGridFeatures, columns, data: rows,
    getRowId: (r: Rec, i: number) => `${r.day ?? ""}${r.hour_of_day ?? i}`,
    // Every hour on one page: a day is 24 rows.
    state: { sorting, pagination: { pageIndex: 0, pageSize: 24 } },
    onSortingChange: setSorting,
  });

  if (error && !data) {
    return (
      <Empty>
        <EmptyHeader><EmptyTitle>Could not load the tracker</EmptyTitle><EmptyDescription>{error}.</EmptyDescription></EmptyHeader>
        <EmptyContent><Button size="sm" onClick={onRefresh}><RefreshCwIcon aria-hidden="true" />Retry</Button></EmptyContent>
      </Empty>
    );
  }
  const waiting = loading && !data;
  const chart = CHART.find((m) => m[0] === metric)!;

  return (
    <div className="flex min-w-0 flex-col gap-6">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
        <span>{t ? `${nice(t.day)} · ${t.hours ?? rows.length} hours in${c ? ` · compared with ${nice(c.day)}` : ""}` : "Loading…"}</span>
        {LEGEND.map(([name, dot]) => <span key={name} className="flex items-center gap-1.5"><span className={`size-2 rounded-full ${dot}`} />{name}</span>)}
      </div>

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
        {HEROES.map(([key, label, format, points]) => (
          <HoverCard key={key}>
          {/* Pointing at a card opens its full-day chart; the card itself does not change. */}
          <HoverCardTrigger render={<Card size="sm" tabIndex={0} />}>
            <CardHeader>
              <CardDescription>{label}</CardDescription>
              <CardTitle className={`text-2xl font-semibold tracking-tight tabular-nums ${SOURCE[key] ?? ""}`}>
                {waiting ? <Skeleton className="h-8 w-28" /> : show(t?.[key], format)}
              </CardTitle>
              <CardAction><Change now={t?.[key]} then={c?.[key]} points={points} /></CardAction>
            </CardHeader>
            <CardContent>
              {waiting ? <Skeleton className="h-10 w-full" /> : (
                <ChartContainer config={config} className="aspect-auto h-10 w-full">
                  <LineChart data={byHour(key)} margin={{ top: 4, bottom: 4, left: 2, right: 2 }}>
                    <Line dataKey="then" stroke="var(--color-then)" strokeDasharray="3 3" dot={false} isAnimationActive={false} />
                    <Line dataKey="now" stroke="var(--color-now)" strokeWidth={2} dot={false} isAnimationActive={false} />
                  </LineChart>
                </ChartContainer>
              )}
            </CardContent>
          </HoverCardTrigger>
          <HoverCardContent align="start" className="flex w-[min(560px,90vw)] flex-col gap-2 p-4">
            <div className="flex flex-col gap-0.5">
              <span className="text-sm font-medium">{label} by hour</span>
              <span className="text-xs text-muted-foreground">{ABOUT[key]}{c ? ` Dashed is ${nice(c.day)}.` : ""}</span>
            </div>
            <ChartContainer config={config} className="aspect-auto h-44 w-full">
              <LineChart data={byHour(key)} margin={{ left: 4, right: 12, top: 4 }}>
                <CartesianGrid vertical={false} />
                <XAxis dataKey="hour" tickLine={false} axisLine={false} interval={3} />
                <YAxis tickLine={false} axisLine={false} width={64} tickFormatter={(v) => format(Number(v))} />
                <ChartTooltip content={<ChartTooltipContent />} />
                <Line dataKey="then" stroke="var(--color-then)" strokeDasharray="4 4" dot={false} isAnimationActive={false} />
                <Line dataKey="now" stroke="var(--color-now)" strokeWidth={2} dot={{ r: 2 }} isAnimationActive={false} />
              </LineChart>
            </ChartContainer>
          </HoverCardContent>
          </HoverCard>
        ))}
      </div>

      <Card size="sm">
        <CardHeader><CardTitle>Efficiency and traffic mix</CardTitle><CardDescription>What each session and each rupee of spend returned.</CardDescription></CardHeader>
        <CardContent className="grid grid-cols-2 gap-x-6 gap-y-4 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-6">
          {TILES.map(([key, label, format, points]) => (
            <div key={key} className="flex min-w-0 flex-col gap-0.5">
              <span className="truncate text-xs text-muted-foreground">{label}</span>
              {waiting ? <Skeleton className="h-6 w-20" /> : <span className={`text-base font-semibold tabular-nums ${SOURCE[key] ?? ""}`}>{show(t?.[key], format)}</span>}
              <span><Change now={t?.[key]} then={c?.[key]} points={points} /></span>
            </div>
          ))}
        </CardContent>
      </Card>

      <Card size="sm">
        <CardHeader>
          <CardTitle>{chart[1]} by hour</CardTitle>
          <CardDescription>{c ? `Solid is the selected day, dashed is ${nice(c.day)}.` : "The selected day, hour by hour."}</CardDescription>
          <CardAction>
            <ToggleGroup aria-label="Chart metric" variant="outline" size="sm" value={[metric]} onValueChange={(v) => v[0] && setMetric(v[0])}>
              {CHART.map(([key, label]) => <ToggleGroupItem key={key} value={key}>{label}</ToggleGroupItem>)}
            </ToggleGroup>
          </CardAction>
        </CardHeader>
        <CardContent>
          {waiting ? <Skeleton className="h-64 w-full" /> : (
            <ChartContainer config={config} className="aspect-auto h-64 w-full">
              <LineChart data={byHour(metric)} margin={{ left: 4, right: 12 }}>
                <CartesianGrid vertical={false} />
                <XAxis dataKey="hour" tickLine={false} axisLine={false} interval={2} />
                <YAxis tickLine={false} axisLine={false} width={64} tickFormatter={(v) => chart[2](Number(v))} />
                <ChartTooltip content={<ChartTooltipContent />} />
                <Line dataKey="then" stroke="var(--color-then)" strokeDasharray="4 4" dot={false} isAnimationActive={false} />
                <Line dataKey="now" stroke="var(--color-now)" strokeWidth={2} dot={false} isAnimationActive={false} />
              </LineChart>
            </ChartContainer>
          )}
        </CardContent>
      </Card>

      <DataGrid table={table} recordCount={rows.length} isLoading={waiting} emptyMessage="No hours recorded for this day yet."
                tableLayout={{ headerSticky: true, columnsPinnable: false }}>
        <Card size="sm">
          <CardHeader><CardTitle>Hour by hour</CardTitle><CardDescription>Each figure, the comparison beneath it, and the change. Click a heading to sort.</CardDescription></CardHeader>
          <DataGridContainer className="border-t">
            <DataGridScrollArea><DataGridTable /></DataGridScrollArea>
          </DataGridContainer>
        </Card>
      </DataGrid>
    </div>
  );
}
