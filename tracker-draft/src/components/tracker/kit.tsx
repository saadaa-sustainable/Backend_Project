"use client";

import { useState, type ReactNode } from "react";
import { Chip } from "@/components/base/badges/chip";
import { Button } from "@/components/base/buttons/button";
import { Skeleton } from "@/components/base/skeleton/skeleton";
import { Table, TableBody, TableCell, TableColumn, TableHeader, TableRow } from "@/components/base/table/table";
import type { Delta, Rec } from "@/lib/tracker";
import { cx } from "@/utils/cx";

export type Kpi = { label: string; value: string; delta?: Delta; note?: string; /** Text colour of the figure, e.g. by data source. */ tone?: string };

/** One outlined strip ruled into a cell per figure: BoardUI's sparkline stat
 *  recipe without the chart, for sections that have no hourly series. */
export function Kpis({ items }: { items: Kpi[] }) {
  return (
    <div className="grid w-full grid-cols-2 overflow-hidden rounded-2xl border border-border-table md:grid-cols-3 xl:grid-cols-6">
      {items.map((k) => (
        <section key={k.label} className="-mb-px -me-px flex min-w-0 flex-col gap-0.5 border-b border-e border-separator-border p-4">
          <p className="truncate text-body-medium text-text-secondary">{k.label}</p>
          <div className="flex flex-wrap items-center gap-2">
            <p className={cx("text-title-2-medium whitespace-nowrap tabular-nums", k.tone ?? "text-text-primary")}>{k.value}</p>
            {k.delta && <Chip variant="bold" color={k.delta.color}>{k.delta.text}</Chip>}
          </div>
          {k.note && <p className="truncate text-body-2-medium text-text-tertiary tabular-nums">{k.note}</p>}
        </section>
      ))}
    </div>
  );
}

export type Col = { h: string; cell: (r: Rec, i: number) => ReactNode; text?: boolean };

/** A BoardUI table from column definitions. The first column names the row;
 *  figures are right-aligned. Long lists open at `limit` rows. */
export function DataTable({ label, rows, cols, limit = 25 }: { label: string; rows: Rec[]; cols: Col[]; limit?: number }) {
  const [all, setAll] = useState(false);
  const shown = all ? rows : rows.slice(0, limit);
  if (!rows.length) return <p className="text-body-regular text-text-tertiary">Nothing to show for this selection.</p>;
  return (
    <div className="flex flex-col gap-3">
      <Table aria-label={label} size="sm">
        <TableHeader>
          {cols.map((c, i) => (
            <TableColumn key={c.h} isRowHeader={i === 0} className={cx(i > 0 && !c.text && "text-end")}>{c.h}</TableColumn>
          ))}
        </TableHeader>
        <TableBody>
          {shown.map((r, ri) => (
            <TableRow key={ri}>
              {cols.map((c, i) => (
                <TableCell key={c.h} className={cx("tabular-nums", i > 0 && !c.text && "text-end", (i === 0 || c.text) && "max-w-[340px] truncate")}>
                  {c.cell(r, ri)}
                </TableCell>
              ))}
            </TableRow>
          ))}
        </TableBody>
      </Table>
      {rows.length > limit && (
        <div>
          <Button variant="secondary" size="small" onClick={() => setAll((v) => !v)}>
            {all ? `Show the first ${limit}` : `Show all ${rows.length.toLocaleString("en-IN")} rows`}
          </Button>
        </div>
      )}
    </div>
  );
}

/** A titled block inside a section. */
export function Block({ title, note, children, aside }: { title: string; note?: string; children: ReactNode; aside?: ReactNode }) {
  return (
    <section className="flex min-w-0 flex-col gap-3">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="flex flex-col gap-0.5">
          <h2 className="text-headline-medium text-text-primary">{title}</h2>
          {note && <p className="text-body-regular text-text-secondary">{note}</p>}
        </div>
        {aside}
      </div>
      {children}
    </section>
  );
}

/** Loading and failure, the same way for every section. */
export function Loaded({ state, children }: { state: { data: unknown; error: string | null }; children: ReactNode }) {
  if (state.error && !state.data) return <p className="text-body-regular text-text-error-primary">Could not load this section: {state.error}.</p>;
  if (!state.data) return <Skeleton className="h-64 w-full rounded-2xl" />;
  return <div className="flex flex-col gap-8">{children}</div>;
}

export const chipFor = (d?: Delta) => (d ? <Chip variant="subtle" color={d.color}>{d.text}</Chip> : "—");
