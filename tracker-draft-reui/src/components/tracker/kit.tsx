"use client";

import { useMemo, useRef, useState, type ReactNode } from "react";
import { flushSync } from "react-dom";
import { useTable, type ColumnDef } from "@tanstack/react-table";
import { DownloadIcon } from "lucide-react";

import { Badge } from "@/components/reui/badge";
import { DataGrid, DataGridContainer, dataGridFeatures, type DataGridFeatures } from "@/components/reui/data-grid/data-grid";
import { DataGridScrollArea } from "@/components/reui/data-grid/data-grid-scroll-area";
import { DataGridTable } from "@/components/reui/data-grid/data-grid-table";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardFooter } from "@/components/ui/card";
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty";
import { Input } from "@/components/ui/input";
import { Progress, ProgressLabel, ProgressValue } from "@/components/ui/progress";
import { Skeleton } from "@/components/ui/skeleton";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import type { Delta, Rec } from "@/lib/tracker";

/** The tracker's colour names, as ReUI badge variants. */
const TONES = {
  lime: "success-light", rose: "destructive-light", yellow: "warning-light", orange: "warning-light",
  blue: "info-light", cyan: "info-light", purple: "primary-light", neutral: "secondary",
} as const;
export function Chip({ color = "neutral", children, className }: { color?: string; variant?: string; children: ReactNode; className?: string }) {
  return <Badge size="sm" variant={TONES[color as keyof typeof TONES] ?? "secondary"} className={className}>{children}</Badge>;
}
export const chipFor = (d?: Delta) => (d ? <Chip color={d.color}>{d.text}</Chip> : "—");

export type Kpi = { label: string; value: string; delta?: Delta; note?: string; /** Text colour of the figure, e.g. by data source. */ tone?: string };
/** A card of headline figures for sections that have no hourly series. */
export function Kpis({ items }: { items: Kpi[] }) {
  return (
    <Card size="sm">
      <CardContent className="grid grid-cols-2 gap-x-6 gap-y-4 md:grid-cols-3 xl:grid-cols-6">
        {items.map((k) => (
          <div key={k.label} className="flex min-w-0 flex-col gap-0.5">
            <span className="truncate text-xs text-muted-foreground">{k.label}</span>
            <span className="flex flex-wrap items-center gap-2">
              <span className={`text-lg font-semibold tracking-tight whitespace-nowrap tabular-nums ${k.tone ?? ""}`}>{k.value}</span>
              {k.delta && <Chip color={k.delta.color}>{k.delta.text}</Chip>}
            </span>
            {k.note && <span className="truncate text-xs text-muted-foreground tabular-nums">{k.note}</span>}
          </div>
        ))}
      </CardContent>
    </Card>
  );
}

export type Col = { h: string; cell: (r: Rec, i: number) => ReactNode; text?: boolean };
/** A ReUI data grid from column definitions. The first column names the row;
 *  figures are right-aligned. Long lists open at `limit` rows. */
export function DataTable({ label, rows, cols, limit = 25 }: { label: string; rows: Rec[]; cols: Col[]; limit?: number }) {
  const [all, setAll] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const columns = useMemo<ColumnDef<DataGridFeatures, Rec>[]>(() => cols.map((c, i) => {
    const end = i > 0 && !c.text ? "text-end" : "";
    return {
      id: `${i}`, header: c.h, enableSorting: false, cell: ({ row }) => c.cell(row.original, row.index),
      meta: { headerClassName: end, cellClassName: `tabular-nums ${end} ${i === 0 || c.text ? "max-w-[340px] truncate" : ""}` },
    };
  }), [cols]);
  const table = useTable({
    features: dataGridFeatures, columns, data: rows,
    state: { pagination: { pageIndex: 0, pageSize: all ? Math.max(rows.length, 1) : limit } },
  });
  // The file is the table as drawn, so it can never disagree with the screen; every row is drawn first.
  const exportCsv = () => {
    flushSync(() => setAll(true));
    const lines = [...(box.current?.querySelectorAll("tr") ?? [])].map((tr) =>
      [...tr.querySelectorAll("th,td")].map((c) => `"${(c as HTMLElement).innerText.replace(/\s*\n\s*/g, " | ").replace(/"/g, '""')}"`).join(","));
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob(["﻿" + lines.join("\n")], { type: "text/csv" }));
    a.download = `${label.toLowerCase().replace(/[^a-z0-9]+/g, "-")}.csv`;
    a.click();
    URL.revokeObjectURL(a.href);
  };
  if (!rows.length) return <p className="text-sm text-muted-foreground">Nothing to show for this selection.</p>;
  return (
    <DataGrid table={table} recordCount={rows.length}>
      <Card size="sm" className="gap-0 py-0" ref={box} aria-label={label}>
        <DataGridContainer><DataGridScrollArea><DataGridTable /></DataGridScrollArea></DataGridContainer>
        <CardFooter className="flex flex-wrap items-center gap-2 py-2">
          {rows.length > limit && (
            <Button variant="outline" size="sm" onClick={() => setAll((v) => !v)}>
              {all ? `Show the first ${limit}` : `Show all ${rows.length.toLocaleString("en-IN")} rows`}
            </Button>
          )}
          <Button variant="ghost" size="sm" onClick={exportCsv}><DownloadIcon aria-hidden="true" />Export CSV</Button>
        </CardFooter>
      </Card>
    </DataGrid>
  );
}

/** A titled block inside a section. */
export function Block({ title, note, children, aside }: { title: string; note?: string; children: ReactNode; aside?: ReactNode }) {
  return (
    <section className="flex min-w-0 flex-col gap-3">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="flex flex-col gap-0.5">
          <h2 className="text-base font-semibold tracking-tight">{title}</h2>
          {note && <p className="text-sm text-muted-foreground">{note}</p>}
        </div>
        {aside}
      </div>
      {children}
    </section>
  );
}

/** Loading and failure, the same way for every section. */
export function Loaded({ state, children }: { state: { data: unknown; error: string | null }; children: ReactNode }) {
  if (state.error && !state.data) {
    return <Empty><EmptyHeader><EmptyTitle>Could not load this section</EmptyTitle><EmptyDescription>{state.error}. Press Refresh to try again.</EmptyDescription></EmptyHeader></Empty>;
  }
  if (!state.data) return <Skeleton className="h-64 w-full" />;
  return <div className="flex flex-col gap-8">{children}</div>;
}

/** One choice out of a few. */
export function Pick<T extends string>({ label, value, onChange, options, disabled }: { label: string; value: T; onChange: (v: T) => void; options: [T, string][]; disabled?: boolean }) {
  return (
    <ToggleGroup aria-label={label} variant="outline" size="sm" className="max-w-full flex-wrap" disabled={disabled} value={[value]} onValueChange={(v) => v[0] && onChange(v[0] as T)}>
      {options.map(([k, l]) => <ToggleGroupItem key={k} value={k}>{l}</ToggleGroupItem>)}
    </ToggleGroup>
  );
}

export type Range = { start: string; end: string };
/** First and last day. Reports a range only once both are set and in order. */
export function DateRange({ label, value, onChange, disabled, max }: { label: string; value: Range | null; onChange: (r: Range) => void; disabled?: boolean; max?: string }) {
  const [draft, setDraft] = useState<Partial<Range>>({});
  const shown = { ...value, ...draft };
  const set = (part: Partial<Range>) => {
    const next = { ...shown, ...part };
    if (next.start && next.end && next.start <= next.end) { setDraft({}); onChange(next as Range); } else setDraft(next);
  };
  return (
    <span className="flex flex-wrap items-center gap-1" role="group" aria-label={label}>
      <Input type="date" aria-label={`${label}: first day`} className="w-auto" disabled={disabled} max={max} value={shown.start ?? ""} onChange={(e) => set({ start: e.target.value })} />
      <span className="text-xs text-muted-foreground">to</span>
      <Input type="date" aria-label={`${label}: last day`} className="w-auto" disabled={disabled} max={max} value={shown.end ?? ""} onChange={(e) => set({ end: e.target.value })} />
    </span>
  );
}

export function Meter({ label, value, valueLabel }: { label: string; value: number; valueLabel?: string; size?: string }) {
  return (
    <Progress value={Math.max(0, Math.min(100, value))}>
      <ProgressLabel>{label}</ProgressLabel>
      {valueLabel ? <span className="ms-auto text-sm text-muted-foreground tabular-nums">{valueLabel}</span> : <ProgressValue />}
    </Progress>
  );
}
