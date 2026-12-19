"use client";

import { useMemo, useState, type ReactNode } from "react";
import { useTable, type ColumnDef } from "@tanstack/react-table";
import { DataGrid, dataGridFeatures, type DataGridFeatures } from "@/components/reui/data-grid/data-grid";
import { DataGridColumnHeader } from "@/components/reui/data-grid/data-grid-column-header";
import { DataGridPagination } from "@/components/reui/data-grid/data-grid-pagination";
import { DataGridScrollArea } from "@/components/reui/data-grid/data-grid-scroll-area";
import { DataGridTable } from "@/components/reui/data-grid/data-grid-table";
import { Frame, FrameDescription, FrameFooter, FrameHeader, FramePanel, FrameTitle } from "@/components/reui/frame";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import type { Rec } from "@/lib/api";

export type GridCol = { key: string; title: string; num?: boolean; cell?: (row: Rec) => ReactNode };

/** One table, the same way on every screen: a Frame holding ReUI's data grid,
 *  with search, sorting, paging and its own loading, empty and error states. */
export function Grid({ title, note, rows, cols, state, search, pageSize = 25, aside }: {
  title: string; note?: string; rows: Rec[]; cols: GridCol[];
  state: { loading: boolean; error: string | null; retry: () => void };
  /** Keys the search box looks in. Omit for a table with no search. */
  search?: string[]; pageSize?: number; aside?: ReactNode;
}) {
  const [q, setQ] = useState("");
  const data = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return needle && search ? rows.filter((r) => search.some((k) => String(r[k] ?? "").toLowerCase().includes(needle))) : rows;
  }, [rows, q, search]);
  const columns = useMemo<ColumnDef<DataGridFeatures, Rec>[]>(() => cols.map((c) => ({
    accessorKey: c.key,
    header: ({ column }) => <DataGridColumnHeader title={c.title} column={column} />,
    cell: ({ row }) => (c.cell ? c.cell(row.original) : String(row.original[c.key] ?? "—")),
    meta: {
      skeleton: <Skeleton className="h-4 w-20" />,
      ...(c.num ? { headerClassName: "text-end [&>div]:justify-end", cellClassName: "text-end tabular-nums" } : {}),
    },
  })), [cols]);
  const table = useTable({ features: dataGridFeatures, data, columns, initialState: { pagination: { pageIndex: 0, pageSize } } });
  const failed = !!state.error && !rows.length;

  return (
    <Frame spacing="sm">
      <FrameHeader className="flex flex-row flex-wrap items-center justify-between gap-3 text-start">
        <div className="flex flex-col items-start gap-0.5">
          <FrameTitle>{title}</FrameTitle>
          {note && <FrameDescription>{note}</FrameDescription>}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {aside}
          {search && <Input aria-label={`Search ${title}`} placeholder="Search" value={q} onChange={(e) => setQ(e.target.value)} className="w-56" />}
        </div>
      </FrameHeader>
      <DataGrid table={table} recordCount={data.length} isLoading={state.loading && !rows.length}
                tableLayout={{ dense: true, headerSticky: true, headerBackground: true }}
                tableClassNames={{ base: cols.length > 4 ? "min-w-[720px]" : "min-w-[420px]" }}
                emptyMessage={failed
                  ? <span className="flex items-center justify-center gap-3">Could not load: {state.error}. <Button size="sm" variant="outline" onClick={state.retry}>Retry</Button></span>
                  : q ? "Nothing matches that search." : "No rows yet."}>
        <FramePanel className="p-0">
          <DataGridScrollArea><DataGridTable /></DataGridScrollArea>
        </FramePanel>
        <FrameFooter><DataGridPagination /></FrameFooter>
      </DataGrid>
    </Frame>
  );
}
