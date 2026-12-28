"use client";

/**
 * Last Click UTM, as on the backend dashboard: orders by channel, the
 * matching cascade step by step, the name-miss worklist, the filters and
 * the order table. It reads the tracker's own copies of the three
 * endpoints, which are kept five minutes rather than until the nightly,
 * and follows the tracker's period picker (today by default).
 */

import { useEffect, useMemo, useState, type ReactNode } from "react";
import { RiDownloadLine } from "@remixicon/react";
import { Chip, type ChipColor } from "@/components/base/badges/chip";
import { Button } from "@/components/base/buttons/button";
import { Checkbox } from "@/components/base/checkbox/checkbox";
import { InputBase } from "@/components/base/input/input";
import { SegmentedControl, SegmentedControlItem } from "@/components/base/segmented-control/segmented-control";
import { Block, DataTable, Kpis, Loaded } from "@/components/tracker/kit";
import { apiUrl, cmpNote, cmpWin, delta, inr, isLive, istToday, num, useApi, wakeFetch, winLabel, type Delta, type Rec, type Win } from "@/lib/tracker";
import { cx } from "@/utils/cx";

// One colour per channel and per step, the same in the tile and in the table's chips. Meta and Google keep the tracker's own source colours.
const CHANNEL_COLOR: Record<string, ChipColor> = {
  Meta: "blue", Google: "yellow", "Organic (IG)": "rose", Retention: "purple", "Brand Collab": "orange", AI: "cyan", "Organic (Direct)": "lime", Loyalty: "gray", Other: "neutral",
};
// Written out in full: Tailwind only keeps class names it can read in the source.
const ACCENT: Record<ChipColor, [bar: string, figure: string]> = {
  blue: ["border-t-status-blue-text", "text-status-blue-text"], yellow: ["border-t-status-yellow-text", "text-status-yellow-text"],
  rose: ["border-t-status-rose-text", "text-status-rose-text"], purple: ["border-t-status-purple-text", "text-status-purple-text"],
  orange: ["border-t-status-orange-text", "text-status-orange-text"], cyan: ["border-t-status-cyan-text", "text-status-cyan-text"],
  lime: ["border-t-status-lime-text", "text-status-lime-text"], gray: ["border-t-text-primary", "text-text-primary"],
  neutral: ["border-t-text-tertiary", "text-text-secondary"], soft: ["border-t-text-tertiary", "text-text-secondary"],
};
const CHANNELS = ["Meta", "Google", "Organic (IG)", "Retention", "Brand Collab", "AI", "Organic (Direct)", "Loyalty", "Other"] as const;
// The cascade in the order it is tried; first hit wins, so the steps add up to the order count.
const TIERS = ["ad_direct", "adset_scoped", "edit_name_match", "ad_name_match", "adset_name_miss", "campaign_scoped", "campaign_only", "unmatched"] as const;
type Tier = (typeof TIERS)[number];
const TIER: Record<Tier, { label: string; step: string; title: string; on: string; color: ChipColor; hint: string }> = {
  ad_direct: { label: "Ad Direct", step: "STEP 1", title: "UTM = AD ID", on: "utm_content", color: "lime",
    hint: "utm_content is a numeric ad id that exists in the ad universe. The only exact match in the cascade." },
  adset_scoped: { label: "Adset Scoped", step: "STEP 2", title: "ADSET-SCOPED NAME", on: "utm_content", color: "blue",
    hint: "utm_term names a known adset and utm_content matches an ad name inside it." },
  edit_name_match: { label: "Edit Name Match", step: "STEP 2B", title: "EDIT NAME MATCHES", on: "utm_content", color: "purple",
    hint: "utm_content matched a name the ad used to have. It is frozen at click time, so a renamed ad still carries its old name in the order." },
  ad_name_match: { label: "Ad Name Match", step: "STEP 3", title: "AD NAME", on: "utm_content", color: "cyan",
    hint: "Global ad-name match: exact, then punctuation-normalised, then substring. Ties broken by spend." },
  adset_name_miss: { label: "Adset · Name Miss", step: "—", title: "ADSET · NAME MISS", on: "utm_term", color: "yellow",
    hint: "The adset matched, but utm_content matched no ad name inside it. Adset and campaign are attributed; the ad is not." },
  campaign_scoped: { label: "Campaign Scoped", step: "STEP 4", title: "CAMPAIGN-SCOPED NAME", on: "utm_content", color: "rose",
    hint: "utm_campaign names a known campaign and utm_content narrows to one ad inside it." },
  campaign_only: { label: "Campaign Only", step: "STEP 5", title: "CAMPAIGN ONLY", on: "utm_campaign", color: "orange",
    hint: "The campaign is known but no ad could be resolved." },
  unmatched: { label: "Unmatched", step: "—", title: "UNMATCHED", on: "nothing", color: "neutral",
    hint: "No step resolved. Scope to Meta or Google to read this as a real miss rate; across all orders it is mostly organic traffic." },
};
// adset_name_miss is step 2's failure branch, not a step: it has its own worklist below.
const STEP_TILES = TIERS.filter((t) => t !== "adset_name_miss");
const SCOPES = ["All", "Meta", "Google"] as const;

const BATCH = 500, PAGE = 100;
const dt = (s: string | null) => (s ? new Date(s).toISOString().slice(0, 16).replace("T", " ") : "—");
const tail = (id: string | null) => (id ? id.replace(/^gid:\/\/shopify\/\w+\//, "") : "—");
const clip = (v: string | null, w: string) => <span className={cx("inline-block truncate align-bottom", w)} title={v ?? ""}>{v ?? "—"}</span>;

type ColDef = { key: string; h: string; right?: boolean; get: (r: Rec) => unknown; cell: (r: Rec) => ReactNode };
const COLS: ColDef[] = [
  { key: "created_at", h: "Order Date", get: (r) => r.created_at, cell: (r) => dt(r.created_at) },
  { key: "order_id", h: "Order ID", get: (r) => r.order_id, cell: (r) => tail(r.order_id) },
  { key: "customer_id", h: "Customer ID", get: (r) => r.customer_id, cell: (r) => <span title={r.contact_email ?? undefined}>{tail(r.customer_id)}</span> },
  { key: "customer_num_orders", h: "Orders", right: true, get: (r) => r.customer_num_orders, cell: (r) => num(r.customer_num_orders) },
  { key: "total_price", h: "Total ₹", right: true, get: (r) => r.total_price, cell: (r) => inr(r.total_price) },
  { key: "tier", h: "Tier", get: (r) => r.tier, cell: (r) => { const t = TIER[(r.tier ?? "unmatched") as Tier]; return <Chip variant="subtle" color={t?.color ?? "neutral"}>{t?.label ?? r.tier ?? "—"}</Chip>; } },
  { key: "matched_value", h: "Matched Term", get: (r) => r.matched_value,
    cell: (r) => (r.matched_value ? <span className="inline-block max-w-[260px] truncate align-bottom" title={`matched on ${TIER[r.tier as Tier]?.on ?? "utm field"}: ${r.matched_value}`}>{r.matched_value}</span> : "—") },
  { key: "utm_source", h: "utm_source", get: (r) => r.utm_source, cell: (r) => r.utm_source ?? "—" },
  { key: "utm_medium", h: "utm_medium", get: (r) => r.utm_medium, cell: (r) => r.utm_medium ?? "—" },
  { key: "utm_campaign", h: "utm_campaign", get: (r) => r.utm_campaign, cell: (r) => clip(r.utm_campaign, "max-w-[200px]") },
  { key: "utm_content", h: "utm_content", get: (r) => r.utm_content, cell: (r) => clip(r.utm_content, "max-w-[200px]") },
  { key: "utm_term", h: "utm_term", get: (r) => r.utm_term, cell: (r) => clip(r.utm_term, "max-w-[160px]") },
  { key: "matched_ad_id", h: "Ad ID", get: (r) => r.matched_ad_id, cell: (r) => r.matched_ad_id ?? "—" },
  { key: "matched_adset_id", h: "Adset ID", get: (r) => r.matched_adset_id, cell: (r) => r.matched_adset_id ?? "—" },
  { key: "matched_ad_name", h: "Ad Name", get: (r) => r.matched_ad_name, cell: (r) => clip(r.matched_ad_name, "max-w-[420px]") },
  { key: "matched_campaign_name", h: "Campaign", get: (r) => r.matched_campaign_name, cell: (r) => clip(r.matched_campaign_name, "max-w-[280px]") },
];
// Every column, including the two the table leaves out: this is the file people reconcile against.
const CSV: [string, (r: Rec) => unknown][] = [
  ["Order Date", (r) => r.created_at], ["Order ID", (r) => tail(r.order_id)], ["Customer ID", (r) => (r.customer_id ? tail(r.customer_id) : "")],
  ["Contact Email", (r) => r.contact_email], ["Orders", (r) => r.customer_num_orders], ["Total", (r) => r.total_price], ["Tier", (r) => r.tier],
  ["Matched Term", (r) => r.matched_value], ["Matched On", (r) => (r.matched_value ? TIER[r.tier as Tier]?.on : "")], ["Channel", (r) => r.channel],
  ["Has Match", (r) => r.has_match], ["utm_source", (r) => r.utm_source], ["utm_medium", (r) => r.utm_medium], ["utm_campaign", (r) => r.utm_campaign],
  ["utm_content", (r) => r.utm_content], ["utm_term", (r) => r.utm_term], ["Ad ID", (r) => r.matched_ad_id], ["Adset ID", (r) => r.matched_adset_id],
  ["Ad Name", (r) => r.matched_ad_name], ["Campaign", (r) => r.matched_campaign_name],
];

/** A figure that is also a filter: press to select, as the dashboard's tiles do. */
function Tile({ color, eyebrow, label, value, sub, was, change, badge, hint, selected, dim, onPress }: {
  color: ChipColor; /** The comparison: what the figure was, and the change when the two are comparable. */ was?: string; change?: Delta; eyebrow?: string; label: string; value: string; sub: string; badge?: string; hint?: string; selected: boolean; dim: boolean; onPress: () => void;
}) {
  return (
    <button type="button" aria-pressed={selected} title={hint} onClick={onPress}
            className={cx("flex min-w-0 cursor-pointer flex-col gap-0.5 rounded-2xl border border-t-4 p-4 text-start outline-none focus-visible:ring-2 focus-visible:ring-border-focus",
                          selected ? "border-border-focus bg-background-secondary-default" : "border-border-table bg-background-full hover:bg-background-secondary-default", ACCENT[color][0], dim && "opacity-50")}>
      {eyebrow && <span className="text-caption-1-medium text-text-tertiary">{eyebrow}</span>}
      <span className="flex items-center justify-between gap-2">
        <span className={cx("text-body-medium text-text-secondary", !eyebrow && "truncate")}>{label}</span>
        {badge && <Chip variant="subtle" color={color}>{badge}</Chip>}
      </span>
      <span className="flex flex-wrap items-center gap-2">
        <span className={cx("text-title-2-medium tabular-nums", ACCENT[color][1])}>{value}</span>
        {change && <Chip variant="bold" color={change.color}>{change.text}</Chip>}
      </span>
      <span className="truncate text-body-2-medium tabular-nums text-text-tertiary">{sub}</span>
      {was && <span className="truncate text-body-2-medium tabular-nums text-text-tertiary">{was}</span>}
    </button>
  );
}

function Seg<T extends string>({ label, value, onChange, options }: { label: string; value: T; onChange: (v: T) => void; options: readonly T[] }) {
  return (
    <SegmentedControl aria-label={label} selectedKeys={new Set([value])} onSelectionChange={(keys) => { const k = [...keys][0]; if (k) onChange(k as T); }}>
      {options.map((o) => <SegmentedControlItem key={o} id={o}>{o}</SegmentedControlItem>)}
    </SegmentedControl>
  );
}

/** Comma-separated terms; a leading "!" excludes. The chips show how the field was read. */
function TextFilter({ label, value, onChange, placeholder }: { label: string; value: string; onChange: (v: string) => void; placeholder?: string }) {
  return (
    <label className="flex flex-col gap-1 text-caption-1-medium text-text-tertiary">
      {label}
      <InputBase size="small" aria-label={label} placeholder={placeholder} value={value} onChange={(e) => onChange(e.target.value)} />
      <span className="flex flex-wrap gap-1">
        {value.split(",").map((t) => t.trim()).filter(Boolean).map((t, i) => (
          <Chip key={i} variant="subtle" color={t.startsWith("!") ? "rose" : "lime"}>{t.startsWith("!") ? `EX ${t.slice(1)}` : `IN ${t}`}</Chip>
        ))}
      </span>
    </label>
  );
}

const POP = "absolute top-full z-30 mt-1 flex flex-col gap-2 rounded-2xl border border-border-table bg-background-full p-3 shadow-lg";

export function UtmSection(w: Win) {
  const to = w.day ?? istToday(), from = w.from ?? to;
  const [channel, setChannel] = useState<string>("");
  const [drill, setDrill] = useState(false);
  const [tier, setTier] = useState<Tier | "">("");
  const [sources, setSources] = useState<Set<string>>(new Set());
  const [medium, setMedium] = useState("");
  const [text, setText] = useState({ search: "", utm_campaign: "", utm_content: "", utm_term: "", matched_value: "" });
  const [only, setOnly] = useState<"" | "matched" | "unmatched">("");
  const [scope, setScope] = useState<(typeof SCOPES)[number]>("Meta");
  const [mode, setMode] = useState<"#" | "%">("#");
  const [sort, setSort] = useState<{ key: string; dir: 1 | -1 }>({ key: "created_at", dir: -1 });
  const [page, setPage] = useState(0);
  const [open, setOpen] = useState<"" | "sources" | "advanced">("");
  const [sourceSearch, setSourceSearch] = useState("");
  const [showMisses, setShowMisses] = useState(false);

  // Typing should not send a request per keystroke.
  const [typed, setTyped] = useState(text);
  useEffect(() => { const t = setTimeout(() => setTyped(text), 400); return () => clearTimeout(t); }, [text]);

  const qs = useMemo(() => {
    const p = new URLSearchParams({ from_date: from, to_date: to });
    const put = (k: string, v: string) => v && p.set(k, v);
    put("channel", channel); put("tier", tier); put("utm_source", [...sources].join(",")); put("utm_medium", medium);
    Object.entries(typed).forEach(([k, v]) => put(k, v));
    if (only) p.set(`only_${only}`, "true");
    // The server sorts on these three; every other column is sorted over the rows loaded.
    p.set("sort", ["total_price", "customer_num_orders"].includes(sort.key) ? sort.key : "created_at");
    return p.toString();
  }, [from, to, channel, tier, sources, medium, typed, only, sort.key]);

  const s = useApi(`tracker/last-click-utm?${qs}&limit=${BATCH}&offset=0`, w.tick);
  const misses = useApi(`tracker/last-click-utm/name-misses?from_date=${from}&to_date=${to}&limit=200`, w.tick).data;
  const google = useApi(channel === "Google" ? `tracker/last-click-utm/google-campaign-roas?from_date=${from}&to_date=${to}` : null, w.tick).data;
  const d = s.data;

  // Rows fetched past the first batch, dropped whenever the question changes.
  const [more, setMore] = useState<{ key: string; rows: Rec[] }>({ key: "", rows: [] });
  const [busy, setBusy] = useState(false);
  const key = `${qs}|${w.tick}`;
  const rows = useMemo(() => [...((d?.rows ?? []) as Rec[]), ...(more.key === key ? more.rows : [])], [d, more, key]);
  const total = (d?.total ?? 0) as number;
  const fetchPage = (offset: number): Promise<Rec> =>
    wakeFetch(apiUrl(`tracker/last-click-utm?${qs}&limit=${BATCH}&offset=${offset}`)).then((r) => (r.ok ? r.json() : Promise.reject(new Error(String(r.status)))));
  const loadMore = async () => {
    setBusy(true);
    try { const res = await fetchPage(rows.length); setMore({ key, rows: [...(more.key === key ? more.rows : []), ...res.rows] }); }
    finally { setBusy(false); }
  };
  const exportCsv = async () => {
    setBusy(true);
    try {
      const all = [...rows];
      while (all.length < total) { const res = await fetchPage(all.length); if (!res.rows.length) break; all.push(...res.rows); }
      const lines = [CSV.map(([h]) => h), ...all.map((r) => CSV.map(([, get]) => get(r)))].map((l) => l.map((v) => `"${String(v ?? "").replace(/"/g, '""')}"`).join(","));
      const a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob(["\ufeff" + lines.join("\n")], { type: "text/csv" }));
      a.download = `last_click_utm_${from}_${to}.csv`;
      a.click();
      URL.revokeObjectURL(a.href);
    } finally { setBusy(false); }
  };

  // Options only ever grow, so a value stays pickable after it has been filtered away.
  const [seen, setSeen] = useState<{ sources: string[]; mediums: string[] }>({ sources: [], mediums: [] });
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setSeen((p) => ({
      sources: [...new Set([...p.sources, ...rows.map((r) => r.utm_source).filter(Boolean)])].sort(),
      mediums: [...new Set([...p.mediums, ...rows.map((r) => r.utm_medium).filter(Boolean)])].sort(),
    }));
  }, [rows]);

  const cols = useMemo(() => {
    if (channel !== "Google") return COLS;
    const of = (r: Rec) => (r.matched_campaign_id ? (google as Rec | null)?.[r.matched_campaign_id] : undefined);
    const roas: ColDef = { key: "google_campaign_roas", h: "Campaign ROAS (last click)", right: true, get: (r) => of(r)?.roas ?? null,
      cell: (r) => { const g = of(r); return g ? <span title={`${g.orders} last-click orders · ${inr(g.sales)} sales ÷ ${inr(g.spend)} spend, in the date range`}>{g.roas == null ? "no spend" : `${g.roas.toFixed(2)}x`}</span> : "—"; } };
    return [...COLS, roas];
  }, [channel, google]);
  const sorted = useMemo(() => {
    const col = cols.find((c) => c.key === sort.key);
    if (!col) return rows;
    const empty = (v: unknown) => v == null || v === "";
    return [...rows].sort((a, b) => {
      const av = col.get(a), bv = col.get(b);
      if (empty(av) || empty(bv)) return empty(av) === empty(bv) ? 0 : empty(av) ? 1 : -1;   // blanks last, either direction
      return (typeof av === "number" && typeof bv === "number" ? av - bv : String(av).localeCompare(String(bv))) * sort.dir;
    });
  }, [rows, sort, cols]);
  const pages = Math.max(1, Math.ceil(sorted.length / PAGE)), at = Math.min(page, pages - 1);
  const shown = sorted.slice(at * PAGE, (at + 1) * PAGE);

  // The channel tiles are the server's totals for the whole period; only the date range narrows them.
  const counts = (d?.channel_counts ?? {}) as Record<string, { count: number; sales: number }>;
  const allOrders = Object.values(counts).reduce((n, c) => n + c.count, 0), allSales = Object.values(counts).reduce((n, c) => n + c.sales, 0);
  const steps = ((scope === "All" ? d?.tier_summary : d?.tier_by_channel?.[scope]) ?? {}) as Record<string, { count: number; sales: number }>;
  // The comparison window's totals; one row is asked for because only the summaries are read.
  const cw = cmpWin(w), cd = useApi(cw ? `tracker/last-click-utm?from_date=${cw.from ?? cw.day}&to_date=${cw.day}&limit=1&offset=0` : null, w.tick).data;
  type Counts = Record<string, { count: number; sales: number }>;
  const wasCounts = (cd?.channel_counts ?? null) as Counts | null, wasSteps = (cd ? (scope === "All" ? cd.tier_summary : cd.tier_by_channel?.[scope]) ?? {} : null) as Counts | null;
  const live = isLive(w), cmpText = cd ? cmpNote(cw, live) : null;
  const against = (now: number, m: Counts | null, k: string) => (m && cw ? { was: `${num(m[k]?.count ?? 0)} on ${winLabel(cw)}`, change: live ? undefined : delta(now, m[k]?.count) } : {});
  const scopeOrders = Object.values(steps).reduce((n, c) => n + c.count, 0), scopeSales = Object.values(steps).reduce((n, c) => n + c.sales, 0);
  const matched = TIERS.filter((t) => t !== "unmatched").reduce((n, t) => n + (steps[t]?.count ?? 0), 0);
  const drillRows = ((d?.channel_sources?.[channel] ?? []) as Rec[]);
  const advanced = [typed.utm_campaign, typed.utm_content, typed.utm_term, typed.matched_value, only].filter(Boolean).length;
  const clear = () => { setChannel(""); setDrill(false); setTier(""); setSources(new Set()); setMedium(""); setOnly(""); setText({ search: "", utm_campaign: "", utm_content: "", utm_term: "", matched_value: "" }); };
  const pickSources = (next: Set<string>) => { setSources(next); setPage(0); };

  return (
    <Loaded state={s}>
      {d && <>
        <Block title="Orders by channel" note={`Last click, from the order's UTM · refreshed hourly${cmpText ? ` · ${cmpText}` : ""}`}
               aside={<Button variant="ghost" size="small" onClick={() => { setChannel(""); setDrill(false); }}>all channels · {num(allOrders)} orders · {inr(allSales)}</Button>}>
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
            {CHANNELS.map((ch) => ({ ch, c: counts[ch] ?? { count: 0, sales: 0 } })).sort((a, b) => b.c.count - a.c.count).map(({ ch, c }) => (
              <Tile key={ch} color={CHANNEL_COLOR[ch]} label={ch} value={num(c.count)} sub={inr(c.sales)} {...against(c.count, wasCounts, ch)} badge={`${(allOrders ? (c.count / allOrders) * 100 : 0).toFixed(1)}%`}
                    dim={!c.count} selected={channel === ch}
                    onPress={() => { if (channel === ch) setDrill((v) => !v); else { setChannel(ch); setDrill(true); setPage(0); } }} />
            ))}
          </div>
          {drill && channel && (
            <div className="rounded-2xl border border-border-table p-4">
              <p className="mb-2 flex items-center justify-between text-body-medium text-text-primary">
                <span>{channel} · utm_source breakdown <span className="text-body-2-medium text-text-tertiary">({drillRows.length} sources)</span></span>
                <Button variant="ghost" size="small" onClick={() => setDrill(false)}>Close</Button>
              </p>
              <DataTable label={`${channel} sources`} limit={10} rows={drillRows} cols={[
                { h: "utm_source", cell: (r) => (r.utm_source
                  ? <button type="button" className="cursor-pointer underline-offset-2 hover:underline" onClick={() => pickSources(new Set([r.utm_source]))}>{r.utm_source}</button> : "(none)") },
                { h: "Orders", cell: (r) => num(r.count) },
                { h: "Sales", cell: (r) => inr(r.sales) },
                { h: "Share", cell: (r) => `${((r.count / (counts[channel]?.count || 1)) * 100).toFixed(1)}%` },
              ]} />
            </div>
          )}
        </Block>

        <Block title="Stepwise matching"
               note={`${num(scopeOrders)} ${scope === "All" ? "orders" : `${scope} orders`} in range · ${(scopeOrders ? (matched / scopeOrders) * 100 : 0).toFixed(1)}% resolved to a campaign or better · ${inr(scopeSales)}`}
               aside={<span className="flex flex-wrap items-center gap-2">
                 <Seg label="Which orders the cascade is read over" value={scope} onChange={setScope} options={SCOPES} />
                 <Seg label="Lead with the count or its share" value={mode} onChange={setMode} options={["#", "%"] as const} />
               </span>}>
          {scopeOrders > 0 && matched === 0 && (
            <p className="text-body-regular text-text-secondary">No {scope} order resolves to an ad, so everything here lands at Unmatched.</p>
          )}
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-7">
            {STEP_TILES.map((t) => {
              const c = steps[t] ?? { count: 0, sales: 0 }, share = `${(scopeOrders ? (c.count / scopeOrders) * 100 : 0).toFixed(1)}%`;
              return (
                <Tile key={t} color={TIER[t].color} eyebrow={TIER[t].step} label={TIER[t].title} hint={TIER[t].hint} value={mode === "#" ? num(c.count) : share}
                      sub={`${mode === "#" ? share : num(c.count)} · ${inr(c.sales)}`} {...against(c.count, wasSteps, t)} dim={!c.count} selected={tier === t}
                      onPress={() => { if (tier === t) { setTier(""); return; } setTier(t); setPage(0); if (scope !== "All") { setChannel(scope); setDrill(false); } }} />
              );
            })}
          </div>
        </Block>

        <Block title="Adset matched · ad name failed" note="Step 2's failures, not a step of their own: the adset matched, the ad name did not">
          {!misses ? <p className="text-body-regular text-text-tertiary">Loading…</p>
            : !misses.total_orders ? <p className="text-body-regular text-text-tertiary">No name misses in this window: every order whose adset matched also matched an ad name.</p>
            : <>
              <Kpis items={[
                { label: "Orders affected", value: num(misses.total_orders), note: `${inr(misses.total_sales)} attributed to an adset, not to an ad` },
                { label: "Distinct mismatches", value: num(misses.total_rows), note: "utm_content × adset pairs to fix" },
                { label: "Adsets involved", value: num(misses.adsets_affected), note: misses.adsets_affected > 0 && misses.total_rows > misses.adsets_affected ? `${(misses.total_rows / misses.adsets_affected).toFixed(1)} bad names per adset` : "one mismatch each" },
                { label: "No ads held", value: num(misses.rows_without_ads), note: "missing ads, not drifted names" },
              ]} />
              <div><Button variant="secondary" size="small" onClick={() => setShowMisses((v) => !v)}>{showMisses ? "Hide the mismatches" : `Show the ${num(misses.total_rows)} mismatches`}</Button></div>
              {showMisses && (
                <DataTable label="Name misses" rows={misses.rows as Rec[]} cols={[
                  { h: "utm_content said", cell: (r) => r.utm_content || "—" },
                  { h: "Ads actually in that adset", text: true, cell: (r) => (r.ads_in_adset === 0 ? "No ads held for this adset: nothing to match against"
                    : <span className="flex flex-col">{(r.candidate_ad_names as string[]).map((n, j) => <span key={j} className="truncate">{n}</span>)}
                        {r.ads_in_adset > r.candidate_ad_names.length && <span className="text-text-tertiary">+{r.ads_in_adset - r.candidate_ad_names.length} more</span>}</span>) },
                  { h: "Adset / Campaign", text: true, cell: (r) => <span className="flex flex-col"><span className="truncate" title={r.adset_name ?? ""}>{r.adset_name ?? "—"}</span>
                    <span className="truncate text-text-tertiary" title={r.campaign_name ?? ""}>{r.campaign_name ?? "—"}</span><span className="text-text-tertiary">{r.utm_term ?? "—"}</span></span> },
                  { h: "Orders", cell: (r) => num(r.orders) },
                  { h: "Sales", cell: (r) => inr(r.sales) },
                ]} />
              )}
            </>}
        </Block>

        <Block title="Orders" note={`${num(total)} orders match · ${from === to ? from : `${from} to ${to}`}`}
               aside={<Button variant="ghost" size="small" leadingIcon={RiDownloadLine} disabled={busy || !total} onClick={exportCsv}>{busy ? "Working…" : "Export CSV (all columns)"}</Button>}>
          <div className="flex flex-wrap items-center gap-2">
            <div className="relative">
              <Button variant="secondary" size="small" onClick={() => setOpen(open === "sources" ? "" : "sources")}>utm_source: {sources.size ? `${sources.size} selected` : "All"}</Button>
              {open === "sources" && (
                <div className={cx(POP, "start-0 max-h-80 w-72 overflow-auto")}>
                  <InputBase size="small" type="search" aria-label="Search sources" placeholder="Search sources…" value={sourceSearch} onChange={(e) => setSourceSearch(e.target.value)} />
                  <span className="flex gap-2">
                    <Button variant="ghost" size="small" onClick={() => pickSources(new Set())}>Clear</Button>
                    <Button variant="ghost" size="small" onClick={() => pickSources(new Set([...sources, ...seen.sources.filter((x) => x.toLowerCase().includes(sourceSearch.toLowerCase()))]))}>All (filtered)</Button>
                  </span>
                  {seen.sources.filter((x) => x.toLowerCase().includes(sourceSearch.toLowerCase())).map((x) => (
                    <Checkbox key={x} size="sm" isSelected={sources.has(x)} onChange={(on) => { const next = new Set(sources); if (on) next.add(x); else next.delete(x); pickSources(next); }}>{x}</Checkbox>
                  ))}
                </div>
              )}
            </div>
            {/* shortcut: a native select, since BoardUI's Select swallows the first click after a choice (see page.tsx). */}
            <select aria-label="utm_medium" value={medium} onChange={(e) => { setMedium(e.target.value); setPage(0); }}
                    className="h-8 cursor-pointer rounded-lg border border-border-table bg-background-full px-2 text-body-2-medium text-text-primary outline-none focus-visible:ring-2 focus-visible:ring-border-focus">
              <option value="">utm_medium: All</option>
              {seen.mediums.map((m) => <option key={m} value={m}>{m}</option>)}
            </select>
            <InputBase size="small" type="search" aria-label="Search order name" placeholder="Search order name…" fieldClassName="w-48" value={text.search} onChange={(e) => setText({ ...text, search: e.target.value })} />
            <div className="relative">
              <Button variant="secondary" size="small" onClick={() => setOpen(open === "advanced" ? "" : "advanced")}>Advanced filters{advanced ? ` · ${advanced}` : ""}</Button>
              {open === "advanced" && (
                <div className={cx(POP, "end-0 w-96 max-w-[90vw]")}>
                  <p className="text-body-2-medium text-text-tertiary">Comma-separated terms. Prefix a term with ! to exclude, e.g. <code>sale, !flash</code>.</p>
                  <TextFilter label="utm_campaign" placeholder="e.g. sale, !flash" value={text.utm_campaign} onChange={(v) => setText({ ...text, utm_campaign: v })} />
                  <TextFilter label="utm_content" value={text.utm_content} onChange={(v) => setText({ ...text, utm_content: v })} />
                  <TextFilter label="utm_term" value={text.utm_term} onChange={(v) => setText({ ...text, utm_term: v })} />
                  <TextFilter label="Matched ad name" placeholder="e.g. SDCP" value={text.matched_value} onChange={(v) => setText({ ...text, matched_value: v })} />
                  <span className="flex gap-4">
                    <Checkbox size="sm" isSelected={only === "matched"} onChange={(on) => setOnly(on ? "matched" : "")}>Only matched</Checkbox>
                    <Checkbox size="sm" isSelected={only === "unmatched"} onChange={(on) => setOnly(on ? "unmatched" : "")}>Only unmatched</Checkbox>
                  </span>
                </div>
              )}
            </div>
            {(channel || tier) && <span className="flex flex-wrap gap-1">
              {channel && <Chip variant="subtle" color={CHANNEL_COLOR[channel] ?? "neutral"}>{channel}</Chip>}
              {tier && <Chip variant="subtle" color={TIER[tier].color}>{TIER[tier].label}</Chip>}
            </span>}
            <Button variant="ghost" size="small" className="ms-auto" onClick={clear}>Clear filters</Button>
          </div>

          {s.error && <p role="alert" className="text-body-regular text-text-error-primary">Could not refresh: {s.error}.</p>}
          <div className={cx("max-h-[70vh] overflow-auto rounded-2xl border border-border-table", s.loading && "opacity-60")}>
            <table className="w-full text-start text-body-2-medium tabular-nums text-text-primary">
              <thead className="sticky top-0 bg-background-secondary-default text-text-tertiary">
                <tr>{cols.map((c) => (
                  <th key={c.key} aria-sort={sort.key === c.key ? (sort.dir === 1 ? "ascending" : "descending") : undefined} className={cx("whitespace-nowrap px-3 py-2 font-normal", c.right ? "text-end" : "text-start")}>
                    <button type="button" className="cursor-pointer hover:text-text-primary" title={`Sort by ${c.h}`}
                            onClick={() => { setSort(sort.key === c.key ? { key: c.key, dir: sort.dir === 1 ? -1 : 1 } : { key: c.key, dir: -1 }); setPage(0); }}>
                      {c.h}{sort.key === c.key && (sort.dir === 1 ? " ▲" : " ▼")}
                    </button>
                  </th>
                ))}</tr>
              </thead>
              <tbody>
                {shown.map((r) => (
                  <tr key={r.order_id} className="border-t border-separator-border hover:bg-background-secondary-default">
                    {cols.map((c) => <td key={c.key} className={cx("whitespace-nowrap px-3 py-1.5", c.right && "text-end")}>{c.cell(r)}</td>)}
                  </tr>
                ))}
                {!shown.length && <tr><td colSpan={cols.length} className="px-4 py-6 text-center text-text-secondary">No orders match these filters in the selected dates.</td></tr>}
              </tbody>
            </table>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-body-2-medium text-text-secondary">
            <span>fetched {num(rows.length)} → shown {num(shown.length)} of {num(sorted.length)} · total in range {num(total)}</span>
            <span className="ms-auto flex items-center gap-2">
              <Button variant="secondary" size="small" disabled={at === 0} onClick={() => setPage(at - 1)}>Prev</Button>
              <span>Page {at + 1} / {pages}</span>
              <Button variant="secondary" size="small" disabled={at >= pages - 1} onClick={() => setPage(at + 1)}>Next</Button>
              {rows.length < total && <Button variant="secondary" size="small" disabled={busy} onClick={loadMore}>{busy ? "Fetching…" : `Fetch next ${BATCH} (${num(rows.length)}/${num(total)})`}</Button>}
            </span>
          </div>
        </Block>
      </>}
    </Loaded>
  );
}
