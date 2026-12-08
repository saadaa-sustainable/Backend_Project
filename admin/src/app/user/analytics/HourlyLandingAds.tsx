"use client";

import { useEffect, useMemo, useState } from "react";

import { ApiError, LandingAdRow, LandingAdsResponse, fetchLandingAds } from "@/lib/api";
import { ExportButton } from "@/components/ExportButton";
import { FilterCell, SectionHeader, Segmented, TableFrame, filterControlClass } from "./SectionChrome";

/**
 * Landing pages, credited through the AD.
 *
 * Hourly Landing Pages credits an order to the URL it was placed on.
 * This credits it to the page the order's ad was built to send people
 * to, wherever on the site the checkout happened. Two views of the same
 * rows: each ad with its landing page, or the ads rolled up per page.
 */

const IST_OFFSET_MIN = 330;
const REFRESH_MS = 15 * 60 * 1000;   // the data behind it is rebuilt hourly

function istToday(): string {
  const now = new Date();
  return new Date(now.getTime() + (IST_OFFSET_MIN + now.getTimezoneOffset()) * 60000)
    .toISOString().slice(0, 10);
}

function daysAgo(iso: string, n: number): string {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() - n);
  return d.toISOString().slice(0, 10);
}

const RANGES = [
  { value: "0", label: "Today" },
  { value: "1", label: "2 days" },
  { value: "6", label: "7 days" },
  { value: "29", label: "30 days" },
];

type View = "ads" | "pages";
type Kind = "money" | "int" | "ratio" | "pct" | "pct2";
const METRICS: { key: keyof LandingAdRow; label: string; kind: Kind }[] = [
  { key: "spend", label: "Meta spend", kind: "money" },
  { key: "impressions", label: "Impressions", kind: "int" },
  { key: "sessions", label: "Sessions", kind: "int" },
  { key: "bounce_rate", label: "Bounce %", kind: "pct" },
  { key: "atc_rate", label: "ATC %", kind: "pct" },
  { key: "orders", label: "Orders", kind: "int" },
  { key: "quantity", label: "Quantity", kind: "int" },
  { key: "revenue", label: "Sales", kind: "money" },
  { key: "new_sales", label: "New customer sales", kind: "money" },
  { key: "rep_sales", label: "Repeat customer sales", kind: "money" },
  { key: "cvr", label: "Conversion %", kind: "pct2" },
  { key: "roas", label: "ROAS", kind: "ratio" },
];

const STATUS: Record<string, string> = {
  match: "Matches",
  mismatch: "Lands elsewhere",
  unmapped: "No page on file",
  no_sessions: "No sessions",
};

// What "Page check" compares: the page the ad is set to open, against
// the page most of the ad's sessions actually landed on.
const PAGE_CHECK_HELP =
  "Compares the landing page set on the ad with the page most of the ad's sessions actually opened on.\n"
  + "• Matches — they are the same page\n"
  + "• Lands elsewhere — most sessions opened on a different page (hover the cell to see which)\n"
  + "• No page on file — we have no landing page for this ad\n"
  + "• No sessions — the ad brought no sessions in this window, so there is nothing to compare";

type SortKey = keyof LandingAdRow;
type Sort = { key: SortKey; dir: "asc" | "desc" } | null;

const inr = (n: number) => `₹${Math.round(n).toLocaleString("en-IN")}`;

function cell(v: number | null | undefined, kind: Kind): string {
  if (v === null || v === undefined) return "—";
  if (kind === "money") return inr(v);
  if (kind === "ratio") return `${v.toFixed(2)}×`;
  if (kind === "pct") return `${(v * 100).toFixed(1)}%`;
  if (kind === "pct2") return `${(v * 100).toFixed(2)}%`;
  return Math.round(v).toLocaleString("en-IN");
}

const th = "whitespace-nowrap border-b border-r border-border-soft px-3 py-2 font-medium last:border-r-0";
const td = "border-b border-r border-border-soft px-3 py-2 last:border-r-0";

export function HourlyLandingAds() {
  const [range, setRange] = useState("0");
  const [view, setView] = useState<View>("ads");
  const [search, setSearch] = useState("");
  const [sort, setSort] = useState<Sort>(null);   // null = as served, biggest spend first
  const [data, setData] = useState<LandingAdsResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const [tick, setTick] = useState(0);
  // Recomputed on each tick, so a tab left open rolls over at midnight.
  const today = useMemo(() => istToday(), [tick]);   // eslint-disable-line react-hooks/exhaustive-deps
  const from = useMemo(() => daysAgo(today, Number(range)), [today, range]);

  // No setState in the effect body, as in HourlyTracker: the table keeps
  // the last good figures while it refetches instead of blanking.
  useEffect(() => {
    let cancelled = false;
    fetchLandingAds({ day: today, from_day: from, limit: 500 })
      .then((r) => { if (!cancelled) { setData(r); setError(null); } })
      .catch((e) => { if (!cancelled) setError(e instanceof ApiError ? e.message : String(e)); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [today, from, tick]);

  useEffect(() => {
    const t = setInterval(() => setTick((n) => n + 1), REFRESH_MS);
    return () => clearInterval(t);
  }, []);

  const rows = useMemo(() => {
    if (!data) return [];
    const all = view === "ads" ? data.ads : data.pages;
    const q = search.trim().toLowerCase();
    const found = !q ? all : all.filter((r) =>
      [r.landing_page_path, r.ad_name, r.campaign_name, r.ad_id]
        .some((v) => (v ?? "").toLowerCase().includes(q)));
    if (!sort) return found;
    const val = (r: LandingAdRow) => {
      const v = sort.key === "page_status" ? STATUS[r.page_status ?? ""] : r[sort.key];
      return v === "" ? null : v ?? null;
    };
    // Blanks stay at the bottom whichever way the column is sorted.
    return [...found].sort((a, b) => {
      const x = val(a), y = val(b);
      if (x === null || y === null) return x === y ? 0 : x === null ? 1 : -1;
      const c = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y));
      return sort.dir === "asc" ? c : -c;
    });
  }, [data, view, search, sort]);

  // First click sorts high to low (A to Z for text), the next reverses it.
  const sortTh = (key: SortKey, label: string, extra = "", text = false, title?: string) => {
    const on = sort?.key === key;
    const first = text ? "asc" : "desc";
    return (
      <th key={key} title={title} className={`${extra} ${th}`}
          aria-sort={on ? (sort.dir === "asc" ? "ascending" : "descending") : "none"}>
        <button type="button" className="cursor-pointer whitespace-nowrap uppercase tracking-wide hover:text-text-primary"
                onClick={() => setSort({ key, dir: on && sort.dir === first ? (text ? "desc" : "asc") : first })}>
          {label}<span aria-hidden className="ml-1">{on ? (sort.dir === "asc" ? "▲" : "▼") : "↕"}</span>
        </button>
      </th>
    );
  };

  const exportRows = useMemo(
    () => rows.map((r) => {
      const out: Record<string, string | number> = view === "ads"
        ? { "Ad": r.ad_name ?? r.ad_id, "Ad id": r.ad_id, "Campaign": r.campaign_name ?? "",
            "Landing page": r.landing_page_path ?? "", "Page check": STATUS[r.page_status ?? ""] ?? "" }
        : { "Landing page": r.landing_page_path ?? "(no page on file)", "Ads": r.ad_count ?? 0 };
      for (const m of METRICS) out[m.label] = (r[m.key] as number | null) ?? "";
      return out;
    }),
    [rows, view],
  );

  const f = data?.funnel;

  return (
    <section className="flex flex-col gap-4">
      <SectionHeader title="Landing Pages by Ads">
        <Segmented
          value={view}
          onChange={(v) => setView(v as View)}
          options={[
            { value: "ads", label: "By ad", title: "Each ad with the landing page it points at" },
            { value: "pages", label: "By landing page", title: "The ads rolled up onto their landing page" },
          ]}
        />
        <ExportButton
          rows={exportRows}
          filename={`landing-by-${view}-${from}-to-${today}.csv`}
          disabled={!exportRows.length}
        />
      </SectionHeader>

      <div className="flex flex-wrap items-end gap-3">
        <FilterCell label="Window">
          <select className={filterControlClass} value={range} onChange={(e) => setRange(e.target.value)}>
            {RANGES.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
          </select>
        </FilterCell>
        <FilterCell label={view === "ads" ? "Ad, campaign or page contains" : "Page contains"}>
          <input className={filterControlClass} placeholder="/collections/short-kurtas"
                 value={search} onChange={(e) => setSearch(e.target.value)} />
        </FilterCell>
        {sort && (
          <button type="button" className={filterControlClass} onClick={() => setSort(null)}>
            Clear sort
          </button>
        )}
        <div className="text-[12px] text-text-tertiary">
          {from} to {today} (IST) · rebuilt every hour
        </div>
      </div>

      {f && !data?.empty && (
        <div className="rounded-md border border-border-soft bg-bg-subtle px-3 py-2 text-[12px] text-text-secondary">
          An order counts for the page its <b className="text-text-primary">ad</b> points at, wherever
          on the site it was placed. Of <b className="text-text-primary">{inr(f.store_sales)}</b> store
          sales, <b className="text-text-primary">{inr(f.ad_sales)}</b> came from orders that name a Meta
          ad, and <b className="text-text-primary">{inr(f.mapped_sales)}</b> of that from ads with a
          landing page on file.
        </div>
      )}

      {error && (
        <div className="rounded-md border border-border-soft bg-bg-subtle px-3 py-2 text-[12.5px] text-text-primary">
          {error}
        </div>
      )}
      {loading && !data && <div className="px-1 py-6 text-[13px] text-text-tertiary">Loading…</div>}
      {data?.empty && !loading && (
        <div className="rounded-md border border-border-soft bg-bg-subtle px-3 py-6 text-center text-[13px] text-text-tertiary">
          Nothing collected for this window yet.
        </div>
      )}

      {!!data && !data.empty && (
        <TableFrame
          footer={
            <span className="text-[12px] text-text-tertiary">
              {rows.length.toLocaleString("en-IN")} {view === "ads" ? "ad" : "page"}{rows.length === 1 ? "" : "s"}
              {view === "ads" && data.ad_count > data.ads.length
                ? ` shown of ${data.ad_count.toLocaleString("en-IN")}, the biggest spenders` : ""}
            </span>
          }
        >
          <table className="border-collapse bg-bg-white text-[12.5px]">
            <thead>
              <tr className="bg-bg-white text-left text-[11px] uppercase tracking-wide text-text-tertiary">
                {view === "ads"
                  ? sortTh("ad_name", "Ad", "sticky left-0 z-10 min-w-[260px] bg-bg-white", true)
                  : sortTh("landing_page_path", "Landing page", "sticky left-0 z-10 min-w-[260px] bg-bg-white", true)}
                {view === "ads" ? (
                  <>
                    {sortTh("landing_page_path", "Landing page", "", true)}
                    {sortTh("page_status", "Page check ⓘ", "", true, PAGE_CHECK_HELP)}
                  </>
                ) : sortTh("ad_count", "Ads", "text-right")}
                {METRICS.map((m) => sortTh(m.key, m.label, "text-right"))}
              </tr>
            </thead>
            <tbody>
              {!search && (
                <tr className="bg-bg-subtle font-semibold">
                  <td className={`sticky left-0 z-10 bg-bg-subtle ${td}`}>All ads</td>
                  {view === "ads" ? <><td className={td} /><td className={td} /></>
                    : <td className={`text-right tabular-nums ${td}`}>{data.ad_count.toLocaleString("en-IN")}</td>}
                  {METRICS.map((m) => (
                    <td key={m.key} className={`text-right tabular-nums ${td}`}>
                      {cell(data.totals[m.key] as number | null, m.kind)}
                    </td>
                  ))}
                </tr>
              )}
              {rows.map((r, i) => (
                <tr key={view === "ads" ? r.ad_id : r.landing_page_path ?? `none-${i}`} className="hover:bg-bg-subtle">
                  {view === "ads" ? (
                    <>
                      <td title={`${r.ad_name ?? ""} · ${r.ad_id}${r.campaign_name ? ` · ${r.campaign_name}` : ""}`}
                          className={`sticky left-0 z-10 max-w-[320px] truncate bg-bg-white ${td}`}>
                        {r.ad_name || r.ad_id}
                      </td>
                      <td title={r.landing_page_path ?? ""} className={`max-w-[280px] truncate ${td}`}>
                        {r.landing_page_path ?? "—"}
                      </td>
                      <td title={r.page_status === "mismatch" && r.seen_page ? `Most sessions landed on ${r.seen_page}` : undefined}
                          className={`whitespace-nowrap ${td}`}>
                        {STATUS[r.page_status ?? ""] ?? "—"}
                      </td>
                    </>
                  ) : (
                    <>
                      <td title={r.landing_page_path ?? ""} className={`sticky left-0 z-10 max-w-[320px] truncate bg-bg-white ${td}`}>
                        {r.landing_page_path ?? "(no page on file)"}
                      </td>
                      <td className={`text-right tabular-nums ${td}`}>{(r.ad_count ?? 0).toLocaleString("en-IN")}</td>
                    </>
                  )}
                  {METRICS.map((m) => (
                    <td key={m.key} className={`text-right tabular-nums ${td}`}>
                      {cell(r[m.key] as number | null, m.kind)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </TableFrame>
      )}
    </section>
  );
}
