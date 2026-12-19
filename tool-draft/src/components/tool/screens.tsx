"use client";

import { Area, AreaChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Badge } from "@/components/reui/badge";
import { Meter } from "@/components/base/meter/meter";
import { inr, nice, num, pct, ratio, useApi, x2, type Rec } from "@/lib/api";
import { Grid } from "./grid";
import { Block, Kpis, Loaded } from "./kit";

const when = (iso?: string | null) => (iso ? new Date(iso).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "—");
type Tone = "success" | "warning" | "destructive" | "secondary" | "info";
const STATUS: Record<string, Tone> = { succeeded: "success", success: "success", completed: "success", running: "info", partial: "warning", partial_failure: "warning", failed: "destructive" };
const Status = ({ v }: { v?: string | null }) => <Badge variant={STATUS[String(v ?? "").toLowerCase()] ?? "secondary"}>{v ?? "—"}</Badge>;

/* ------------------------------------------------------------- Dashboard */

export function DashboardScreen() {
  const k = useApi("admin/analytics/dashboard/kpis"), trend = useApi("admin/analytics/dashboard/session-trend");
  const ch = useApi<Rec[]>("admin/analytics/dashboard/channel-breakdown");
  const skus = useApi<Rec[]>("admin/analytics/dashboard/top-cpis-skus"), pages = useApi<Rec[]>("admin/analytics/dashboard/top-landing-pages");
  const d = k.data, points = ((trend.data?.points ?? []) as Rec[]).slice(-90);
  const total = (ch.data ?? []).reduce((a, r) => a + r.value, 0);
  return (
    <div className="flex flex-col gap-8">
      <Loaded state={k}>
        {d && <Kpis items={[
          { label: "Blended spend · all time", value: inr(d.blended_spend), note: `Meta ${inr(d.total_spend)}` },
          { label: "Shopify revenue", value: inr(d.total_shopify_revenue) },
          { label: "Blended MER", value: x2(ratio(d.total_shopify_revenue, d.blended_spend)) },
          { label: "Orders", value: num(d.total_shopify_orders) },
          { label: "New customers", value: num(d.new_customers), note: pct(ratio(d.new_customers, d.total_shopify_orders)) + " of orders" },
          { label: "Meta-attributed revenue", value: inr(d.meta_shopify_revenue), note: `ROAS ${x2(ratio(d.meta_shopify_revenue, d.total_spend))}` },
        ]} />}
      </Loaded>
      <div className="grid gap-8 xl:grid-cols-[2fr_1fr]">
        <Block title="Sessions and ad spend" note="The last 90 days">
          <Loaded state={trend}>
            <div className="h-72 rounded-2xl border border-border-table p-4">
              <ResponsiveContainer width="100%" height="100%">
                <AreaChart data={points} margin={{ left: 0, right: 8, top: 8, bottom: 0 }}>
                  <CartesianGrid vertical={false} stroke="var(--color-separator-border)" />
                  <XAxis dataKey="day" tickFormatter={nice} tickLine={false} axisLine={false} minTickGap={48} fontSize={12} />
                  <YAxis yAxisId="s" tickFormatter={(v) => num(v)} tickLine={false} axisLine={false} width={68} fontSize={12} />
                  <YAxis yAxisId="c" orientation="right" tickFormatter={(v) => `₹${Math.round(v / 1000)}k`} tickLine={false} axisLine={false} width={56} fontSize={12} />
                  <Tooltip labelFormatter={(l) => nice(String(l))} formatter={(v, n) => [n === "Ad spend" ? inr(Number(v)) : num(Number(v)), n]} />
                  <Area yAxisId="s" type="monotone" dataKey="sessions" name="Sessions" stroke="#2563eb" fill="#2563eb" fillOpacity={0.12} strokeWidth={2} />
                  <Area yAxisId="c" type="monotone" dataKey="ad_spend" name="Ad spend" stroke="#f97316" fill="#f97316" fillOpacity={0.08} strokeWidth={2} />
                </AreaChart>
              </ResponsiveContainer>
            </div>
          </Loaded>
        </Block>
        <Block title="Revenue by channel">
          <Loaded state={ch}>
            <div className="flex flex-col gap-3 rounded-2xl border border-border-table p-4">
              {(ch.data ?? []).slice(0, 7).map((r) => (
                <Meter key={r.label} label={r.label} size="sm" value={total ? (r.value / total) * 100 : 0} tone="success" valueLabel={inr(r.value)} />
              ))}
            </div>
          </Loaded>
        </Block>
      </div>
      <div className="grid gap-8 xl:grid-cols-2">
        <Grid title="Top products by spend" state={skus} rows={skus.data ?? []} pageSize={5} cols={[
          { key: "master_sku", title: "Master SKU" },
          { key: "ad_spend", title: "Ad spend", num: true, cell: (r) => inr(r.ad_spend) },
          { key: "cost_per_ncp", title: "Cost per new customer", num: true, cell: (r) => inr(r.cost_per_ncp) },
        ]} />
        <Grid title="Top landing pages" state={pages} rows={pages.data ?? []} pageSize={5} cols={[
          { key: "landing_page_path", title: "Page" },
          { key: "sessions", title: "Sessions", num: true, cell: (r) => num(r.sessions) },
          { key: "ad_spend", title: "Ad spend", num: true, cell: (r) => inr(r.ad_spend) },
        ]} />
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ CPIS */

export function CpisScreen() {
  const s = useApi("admin/analytics/cpis-utm?limit=200"), d = s.data, rows = (d?.rows ?? []) as Rec[];
  return (
    <div className="flex flex-col gap-8">
      <Loaded state={s}>
        {d && <Kpis items={[
          { label: "Meta spend", value: inr(d.meta_total_spend), note: d.spend_through ? `Through ${nice(d.spend_through)}` : undefined },
          { label: "Attributed spend", value: pct(ratio(d.attributed_spend, d.meta_total_spend)) },
          { label: "Paid revenue", value: inr(d.paid_revenue) },
          { label: "Total revenue", value: inr(d.total_revenue) },
          { label: "Attributed orders", value: num(d.attributed_orders_distinct) },
          { label: "Products", value: num(d.total) },
        ]} />}
      </Loaded>
      <Grid title="Cost per item sold" note="One row per master SKU, for the default window" state={s} rows={rows} search={["master_sku", "product_name", "category"]} cols={[
        { key: "master_sku", title: "Master SKU", cell: (r) => <span className="font-medium">{r.master_sku}</span> },
        { key: "product_name", title: "Product" },
        { key: "category", title: "Category", cell: (r) => (r.category ? <Badge variant="outline">{r.category}</Badge> : "—") },
        { key: "available_variant_count", title: "Variants in stock", num: true, cell: (r) => `${num(r.available_variant_count)} / ${num(r.variant_count)}` },
        { key: "name_matched_ads", title: "Ads", num: true, cell: (r) => num(r.name_matched_ads) },
        { key: "name_matched_spend", title: "Ad spend", num: true, cell: (r) => inr(r.name_matched_spend) },
        { key: "price_min", title: "Price", num: true, cell: (r) => (r.price_min === r.price_max ? inr(r.price_min) : `${inr(r.price_min)}–${inr(r.price_max)}`) },
      ]} />
    </div>
  );
}

/* ----------------------------------------------------------- Ads Analyse */

const CAT: Record<string, Tone> = { Winner: "success", "Incremental Winner": "success", Discarded: "destructive", "Result Awaited": "warning" };

export function AdsScreen() {
  const s = useApi("admin/analytics/ads-analyse?limit=200"), d = s.data, t = (d?.totals ?? {}) as Rec;
  return (
    <div className="flex flex-col gap-8">
      <Loaded state={s}>
        {d && <Kpis items={[
          { label: "Ads", value: num(d.total) },
          { label: "Spend", value: inr(t.spend) },
          { label: "Meta purchase value", value: inr(t.conv_value), note: `ROAS ${x2(ratio(t.conv_value, t.spend))}` },
          { label: "Shopify revenue", value: inr(t.shopify_revenue), note: `ROAS ${x2(ratio(t.shopify_revenue, t.spend))}` },
          { label: "New customers", value: num(t.ncp_count) },
          { label: "Winners", value: num(d.category_counts?.Winner), note: `${num(d.category_counts?.Discarded)} discarded` },
        ]} />}
      </Loaded>
      <Grid title="Ads" note={d ? `The top 200 of ${num(d.total)} by spend` : undefined} state={s} rows={(d?.rows ?? []) as Rec[]} search={["ad_name", "campaign_name", "adset_name"]} cols={[
        { key: "ad_name", title: "Ad", cell: (r) => <span className="block max-w-80 truncate font-medium" title={r.ad_name}>{r.ad_name}</span> },
        { key: "category", title: "Verdict", cell: (r) => (r.category ? <Badge variant={CAT[r.category] ?? "secondary"}>{r.category}</Badge> : "—") },
        { key: "ad_effective_status", title: "Status", cell: (r) => <Badge variant="outline">{String(r.ad_effective_status ?? "—").replaceAll("_", " ").toLowerCase()}</Badge> },
        { key: "campaign_name", title: "Campaign", cell: (r) => <span className="block max-w-64 truncate" title={r.campaign_name}>{r.campaign_name}</span> },
        { key: "account_name", title: "Account" },
        { key: "spend", title: "Spend", num: true, cell: (r) => inr(r.spend) },
        { key: "impressions", title: "Impressions", num: true, cell: (r) => num(r.impressions) },
        { key: "reach", title: "Reach", num: true, cell: (r) => num(r.reach) },
      ]} />
    </div>
  );
}

/* ---------------------------------------------------------------- Schema */

export function SchemaScreen() {
  const s = useApi("admin/tables"), tables = (s.data?.tables ?? []) as Rec[];
  const rows = tables.map((t) => ({ name: t.name, row_count: t.row_count, columns: t.columns?.length ?? 0, computed: (t.columns ?? []).filter((c: Rec) => c.kind && c.kind !== "base").length }));
  return (
    <div className="flex flex-col gap-8">
      <Loaded state={s}>
        <Kpis items={[
          { label: "Tables", value: num(rows.length) },
          { label: "Rows", value: num(rows.reduce((a, r) => a + (r.row_count ?? 0), 0)) },
          { label: "Columns", value: num(rows.reduce((a, r) => a + r.columns, 0)) },
          { label: "Largest table", value: [...rows].sort((a, b) => (b.row_count ?? 0) - (a.row_count ?? 0))[0]?.name ?? "—" },
        ]} />
      </Loaded>
      <Grid title="Tables" note="Every table the analytical database holds" state={s} rows={rows} search={["name"]} cols={[
        { key: "name", title: "Table", cell: (r) => <code className="font-medium">{r.name}</code> },
        { key: "row_count", title: "Rows", num: true, cell: (r) => num(r.row_count) },
        { key: "columns", title: "Columns", num: true },
        { key: "computed", title: "Custom columns", num: true, cell: (r) => (r.computed ? num(r.computed) : "—") },
      ]} />
    </div>
  );
}

/* ----------------------------------------------------------------- Admin */

const BATCH_COLS = [
  { key: "endpoint", title: "Source", cell: (r: Rec) => <span className="font-medium">{r.endpoint}</span> },
  { key: "account_name", title: "Account" },
  { key: "sync_type", title: "Run type", cell: (r: Rec) => <Badge variant="outline">{r.sync_type}</Badge> },
  { key: "status", title: "Status", cell: (r: Rec) => <Status v={r.status} /> },
  { key: "records_fetched", title: "Fetched", num: true, cell: (r: Rec) => num(r.records_fetched) },
  { key: "records_failed", title: "Failed", num: true, cell: (r: Rec) => num(r.records_failed) },
  { key: "started_at", title: "Started", cell: (r: Rec) => when(r.started_at) },
  { key: "triggered_by", title: "Started by" },
];

export function SyncScreen() {
  const s = useApi("status"), d = s.data, sched = useApi("admin/scheduler").data;
  return (
    <div className="flex flex-col gap-8">
      <Loaded state={s}>
        {d && <Kpis items={[
          { label: "Recent runs", value: num(d.total_batches) },
          { label: "Succeeded", value: num(d.succeeded) },
          { label: "Partly failed", value: num(d.partial_failures) },
          { label: "Failed", value: num(d.failed), tone: d.failed ? "text-text-error-primary" : undefined },
          { label: "Running now", value: num(d.running) },
          { label: "In-app scheduler", value: sched ? (sched.enabled ? "On" : "Off") : "—", note: "The nightly runs on GitHub Actions" },
        ]} />}
      </Loaded>
      <Grid title="Recent sync runs" state={s} rows={(d?.recent_batches ?? []) as Rec[]} search={["endpoint", "account_name", "status"]} cols={BATCH_COLS} />
    </div>
  );
}

export function ErrorsScreen() {
  const s = useApi<Rec[]>("failed-jobs"), rows = s.data ?? [];
  const open = rows.filter((r) => !r.resolved).length;
  return (
    <div className="flex flex-col gap-8">
      <Loaded state={s}>
        <Kpis items={[
          { label: "Failed jobs", value: num(rows.length), note: "The latest 100" },
          { label: "Unresolved", value: num(open), tone: open ? "text-text-error-primary" : undefined },
          { label: "Resolved", value: num(rows.length - open) },
          { label: "Sources affected", value: num(new Set(rows.map((r) => r.endpoint)).size) },
        ]} />
      </Loaded>
      <Grid title="Failed jobs" note="A failed request is kept here until it is retried and succeeds" state={s} rows={rows} search={["endpoint", "account_name", "error_message"]} cols={[
        { key: "endpoint", title: "Source", cell: (r) => <span className="font-medium">{r.endpoint}</span> },
        { key: "account_name", title: "Account" },
        { key: "resolved", title: "State", cell: (r) => <Badge variant={r.resolved ? "success" : "destructive"}>{r.resolved ? "Resolved" : "Open"}</Badge> },
        { key: "attempt_count", title: "Attempts", num: true },
        { key: "error_message", title: "Error", cell: (r) => <span className="block max-w-[28rem] truncate" title={r.error_message}>{r.error_message}</span> },
        { key: "last_attempted_at", title: "Last tried", cell: (r) => when(r.last_attempted_at) },
      ]} />
    </div>
  );
}

export function LogsScreen() {
  const s = useApi<Rec[]>("logs");
  return <Grid title="Fetch log" note="Every fetch the backend has run, newest first" state={s} rows={s.data ?? []} search={["endpoint", "account_name", "status", "triggered_by"]} cols={BATCH_COLS} />;
}

export function FlattenScreen() {
  const s = useApi<Rec[]>("admin/flatten/jobs"), rows = s.data ?? [];
  return (
    <Grid title="Build jobs" note="Each job rebuilds reporting tables from the raw data. This list is slow to load." state={s} rows={rows} search={["label", "source_table"]} cols={[
      { key: "label", title: "Job", cell: (r) => <span className="font-medium">{r.label}</span> },
      { key: "source_table", title: "Reads", cell: (r) => <code>{r.source_table}</code> },
      { key: "target_tables", title: "Writes", cell: (r) => <span className="block max-w-80 truncate" title={(r.target_tables ?? []).join(", ")}>{(r.target_tables ?? []).join(", ")}</span> },
      { key: "is_stale", title: "Freshness", cell: (r) => <Badge variant={r.is_stale ? "warning" : "success"}>{r.is_stale ? "Behind its source" : "Up to date"}</Badge> },
      { key: "last_run_status", title: "Last run", cell: (r) => <Status v={r.last_run_status} /> },
      { key: "last_run_at", title: "Ran", cell: (r) => when(r.last_run_at) },
      { key: "auto_enabled", title: "Automatic", cell: (r) => (r.auto_enabled ? "Yes" : "No") },
    ]} />
  );
}

/* ------------------------------------------------- Not yet redesigned */

/** A section that exists in today's dashboard and has no draft screen yet. */
export function PlannedScreen({ label, pattern, holds }: { label: string; pattern: "Dashboard grid" | "Table"; holds: string }) {
  return (
    <div className="flex max-w-2xl flex-col gap-3 rounded-2xl border border-dashed border-border-table p-6">
      <Badge variant="secondary">Not redesigned yet</Badge>
      <h2 className="text-headline-medium text-text-primary">{label}</h2>
      <p className="text-body-regular text-text-secondary">{holds}</p>
      <p className="text-body-2-medium text-text-tertiary">
        Planned layout: {pattern === "Table" ? "the table pattern used on CPIS and Ads Analyse (figures on top, one searchable table below)" : "the overview pattern used on Dashboard (figures, a chart, then tables)"}. It stays available in the current dashboard meanwhile.
      </p>
    </div>
  );
}
