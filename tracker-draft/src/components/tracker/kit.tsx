"use client";

import { useRef, useState, type ReactNode } from "react";
import { flushSync } from "react-dom";
import { RiDownloadLine } from "@remixicon/react";
import { Chip } from "@/components/base/badges/chip";
import { Button } from "@/components/base/buttons/button";
import { Skeleton } from "@/components/base/skeleton/skeleton";
import { Table, TableBody, TableCell, TableColumn, TableHeader, TableRow } from "@/components/base/table/table";
import { delta, type Delta, type Rec } from "@/lib/tracker";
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
          <p className={cx("text-title-2-medium whitespace-nowrap tabular-nums", k.tone ?? "text-text-primary")}>{k.value}</p>
          {/* The change sits under the figure, so a long figure cannot push it onto a line of its own in one cell only. */}
          {(k.delta || k.note) && (
            <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-body-2-medium text-text-tertiary tabular-nums">
              {k.delta && <Chip variant="bold" color={k.delta.color}>{k.delta.text}</Chip>}
              {k.note}
            </p>
          )}
        </section>
      ))}
    </div>
  );
}

/** A table figure with its comparison under it: what it was, and the change. `fair` false leaves the change off
 *  (a count still filling up against a finished day). With nothing to compare, it is the plain figure. */
export function Vs({ now, then, format, fair = true }: { now: number | null | undefined; then: number | null | undefined; format: (v: number) => string; fair?: boolean }) {
  if (then == null) return <>{format(now as number)}</>;
  const d = fair ? delta(now, then) : undefined;
  return (
    <span className="inline-flex flex-col items-end gap-0.5">
      <span>{format(now as number)}</span>
      <span className="inline-flex items-center gap-1 text-caption-1-medium text-text-tertiary">{format(then)}{d && <Chip variant="subtle" color={d.color}>{d.text}</Chip>}</span>
    </span>
  );
}

export type Col = { h: string; cell: (r: Rec, i: number) => ReactNode; text?: boolean };

/** A BoardUI table from column definitions. The first column names the row;
 *  figures are right-aligned. Long lists open at `limit` rows. */
export function DataTable({ label, rows, cols, limit = 25 }: { label: string; rows: Rec[]; cols: Col[]; limit?: number }) {
  const [all, setAll] = useState(false);
  const shown = all ? rows : rows.slice(0, limit);
  const box = useRef<HTMLDivElement>(null);
  // The file is the table as drawn, so it can never disagree with the screen; every row is drawn first.
  const exportCsv = () => {
    flushSync(() => setAll(true));
    const lines = [...(box.current?.querySelectorAll("tr") ?? [])].map((tr) =>
      [...tr.querySelectorAll("th,td")].map((c) => `"${(c as HTMLElement).innerText.replace(/\s*\n\s*/g, " | ").replace(/"/g, '""')}"`).join(","));
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob(["\ufeff" + lines.join("\n")], { type: "text/csv" }));
    a.download = `${label.toLowerCase().replace(/[^a-z0-9]+/g, "-")}.csv`;
    a.click();
    URL.revokeObjectURL(a.href);
  };
  if (!rows.length) return <p className="text-body-regular text-text-tertiary">Nothing to show for this selection.</p>;
  return (
    <div className="flex flex-col gap-3" ref={box}>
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
      <div className="flex flex-wrap items-center gap-2">
        {rows.length > limit && (
          <Button variant="secondary" size="small" onClick={() => setAll((v) => !v)}>
            {all ? `Show the first ${limit}` : `Show all ${rows.length.toLocaleString("en-IN")} rows`}
          </Button>
        )}
        <Button variant="ghost" size="small" leadingIcon={RiDownloadLine} onClick={exportCsv}>Export CSV</Button>
      </div>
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
