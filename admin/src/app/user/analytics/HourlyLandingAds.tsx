"use client";

import { useEffect, useMemo, useState } from "react";

import { ApiError, LandingAdRow, LandingAdsResponse, fetchLandingAds } from "@/lib/api";
import { ExportButton } from "@/components/ExportButton";
import { MultiFilter, MultiFilterRule, MultiFilterState } from "./MultiFilter";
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

// "Last N days" are N COMPLETE days ending yesterday, as Shopify counts
// them: a part-day today against whole days would read as a fall.
const RANGES = [
  { value: "today", label: "Today" },
  { value: "1", label: "Yesterday" },
  { value: "3", label: "Last 3 days" },
  { value: "7", label: "Last 7 days" },
  { value: "14", label: "Last 14 days" },
  { value: "30", label: "Last 30 days" },
  { value: "custom", label: "Custom" },
];
const COMPARES = [
  { value: "prev", label: "Previous period" },
  { value: "year", label: "Previous year" },
  { value: "custom", label: "Custom start" },
  { value: "none", label: "No comparison" },
];

const dayCount = (a: string, b: string) =>
  Math.round((Date.parse(`${b}T00:00:00Z`) - Date.parse(`${a}T00:00:00Z`)) / 86400000) + 1;

/** The change against the comparison window, as Shopify shows it: a
 *  percentage of the earlier figure. Nothing when there is no earlier
 *  figure to take a percentage of. */
function Delta({ now, was, kind }: { now: number | null | undefined; was: number | null | undefined; kind: Kind }) {
  if (was === undefined) return null;
  const pct = now == null || was == null || was === 0 ? null : (now - was) / Math.abs(was) * 100;
  const change = pct === null ? "" : Math.abs(pct) < 0.05 ? "0%"
    : `${pct > 0 ? "▲" : "▼"} ${Math.abs(pct).toFixed(Math.abs(pct) < 10 ? 1 : 0)}%`;
  return (
    <div className="whitespace-nowrap text-[10.5px] font-normal text-text-tertiary" title="The comparison window's figure, and the change from it">
      {cell(was, kind)}{change && <span className="ml-1.5">{change}</span>}
    </div>
  );
}

type View = "ads" | "pages";
type Kind = "money" | "int" | "ratio" | "pct" | "pct2";
// Where a column's figure comes from, which colours it: Meta blue,
// Shopify green, and yellow for a ratio worked out from the others.
type Src = "meta" | "shopify" | "calc";
const TINT: Record<Src, string> = {
  meta: "bg-blue-500/10", shopify: "bg-green-500/10", calc: "bg-yellow-500/20",
};
const SRC_KEY: [Src, string][] = [["meta", "Meta"], ["shopify", "Shopify"], ["calc", "Calculated"]];
const METRICS: { key: keyof LandingAdRow; label: string; kind: Kind; src: Src }[] = [
  { key: "spend", label: "Meta spend", kind: "money", src: "meta" },
  { key: "impressions", label: "Impressions", kind: "int", src: "meta" },
  { key: "sessions", label: "Sessions", kind: "int", src: "shopify" },
  { key: "bounce_rate", label: "Bounce %", kind: "pct", src: "calc" },
  { key: "atc_rate", label: "ATC %", kind: "pct", src: "calc" },
  { key: "orders", label: "Orders", kind: "int", src: "shopify" },
  { key: "quantity", label: "Quantity", kind: "int", src: "shopify" },
  { key: "revenue", label: "Sales", kind: "money", src: "shopify" },
  { key: "new_sales", label: "New customer sales", kind: "money", src: "shopify" },
  { key: "rep_sales", label: "Repeat customer sales", kind: "money", src: "shopify" },
  { key: "cvr", label: "Conversion %", kind: "pct2", src: "calc" },
  { key: "roas", label: "ROAS", kind: "ratio", src: "calc" },
];

// The Multi-Filter's fields here. Its rules run in the browser, over
// every ad of the window: the fetch asks for the endpoint's maximum so
// a rule is never judged against only the biggest spenders.
const FILTER_FIELDS = [
  { key: "ad_id", label: "Ad ID" },
  { key: "ad_name", label: "Ad Name" },
  { key: "campaign_name", label: "Campaign" },
  { key: "account_name", label: "Ad Account" },
  { key: "landing_page_path", label: "Landing Page" },
];
const AD_LIMIT = 2000;

/** One rule against one row, the way `_multi_filter_sql` reads it:
 *  the "contains" operators take several space-separated words. */
function ruleHolds(r: LandingAdRow, rule: MultiFilterRule): boolean {
  const have = String(r[rule.field as keyof LandingAdRow] ?? "").toLowerCase();
  const want = rule.value.trim().toLowerCase();
  const words = want.split(/\s+/);
  switch (rule.op) {
    case "contains_all": return words.every((w) => have.includes(w));
    case "contains_any": return words.some((w) => have.includes(w));
    case "contains_none": return !words.some((w) => have.includes(w));
    case "equals": return have === want;
    case "not_equals": return have !== want;
    case "starts_with": return have.startsWith(want);
    case "ends_with": return have.endsWith(want);
    default: return true;
  }
}

function passes(r: LandingAdRow, f: MultiFilterState | null): boolean {
  const hits = (f?.rules ?? []).filter((x) => x.value.trim()).map((x) => ruleHolds(r, x));
  if (!f || !hits.length) return true;
  const all = hits.every(Boolean), any = hits.some(Boolean);
  return f.join === "and" ? all : f.join === "or" ? any : f.join === "nand" ? !all : !any;
}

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
  const [range, setRange] = useState("today");
  const [custom, setCustom] = useState({ from: "", to: "" });
  const [cmpMode, setCmpMode] = useState("prev");
  const [cmpStart, setCmpStart] = useState("");
  const [cmp, setCmp] = useState<LandingAdsResponse | null>(null);
  const [view, setView] = useState<View>("ads");
  const [multiFilter, setMultiFilter] = useState<MultiFilterState | null>(null);
  const [account, setAccount] = useState("");   // "" = every ad account
  const [sort, setSort] = useState<Sort>(null);   // null = as served, biggest spend first
  const [data, setData] = useState<LandingAdsResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const [tick, setTick] = useState(0);
  // Recomputed on each tick, so a tab left open rolls over at midnight.
  const today = useMemo(() => istToday(), [tick]);   // eslint-disable-line react-hooks/exhaustive-deps
  // [from, to]: the window on screen. An unfinished custom range shows today.
  const [from, to] = useMemo(() => {
    if (range === "today") return [today, today];
    if (range === "custom") {
      return custom.from && custom.to && custom.from <= custom.to && custom.to <= today
        ? [custom.from, custom.to] : [today, today];
    }
    return [daysAgo(today, Number(range)), daysAgo(today, 1)];
  }, [today, range, custom]);
  // The comparison window is always as long as the one on screen.
  const [cmpFrom, cmpTo] = useMemo(() => {
    const n = dayCount(from, to);
    if (cmpMode === "none") return ["", ""];
    if (cmpMode === "custom") return cmpStart ? [cmpStart, daysAgo(cmpStart, -(n - 1))] : ["", ""];
    if (cmpMode === "year") return [daysAgo(from, 365), daysAgo(to, 365)];
    return [daysAgo(from, n), daysAgo(from, 1)];
  }, [from, to, cmpMode, cmpStart]);

  // No setState in the effect body, as in HourlyTracker: the table keeps
  // the last good figures while it refetches instead of blanking.
  useEffect(() => {
    let cancelled = false;
    fetchLandingAds({ day: to, from_day: from, limit: AD_LIMIT })
      .then((r) => { if (!cancelled) { setData(r); setError(null); } })
      .catch((e) => { if (!cancelled) setError(e instanceof ApiError ? e.message : String(e)); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [to, from, tick]);

  // The comparison window, fetched on its own so the table never waits on it.
  useEffect(() => {
    let cancelled = false;
    if (!cmpFrom) return;
    fetchLandingAds({ day: cmpTo, from_day: cmpFrom, limit: AD_LIMIT })
      .then((r) => { if (!cancelled) setCmp(r); })
      .catch(() => { if (!cancelled) setCmp(null); });
    return () => { cancelled = true; };
  }, [cmpFrom, cmpTo, tick]);
  // Only a comparison that is for the window asked for: a slower, older
  // answer must not be shown against the new dates.
  const before = cmpFrom && cmp && cmp.from_day === cmpFrom && cmp.to_day === cmpTo ? cmp : null;
  const beforeRow = useMemo(() => {
    const m = new Map<string, LandingAdRow>();
    if (before) for (const r of view === "ads" ? before.ads : before.pages) {
      m.set(view === "ads" ? r.ad_id : r.landing_page_path ?? "", r);
    }
    return m;
  }, [before, view]);

  useEffect(() => {
    const t = setInterval(() => setTick((n) => n + 1), REFRESH_MS);
    return () => clearInterval(t);
  }, []);

  const rows = useMemo(() => {
    if (!data) return [];
    const all = view === "ads" ? data.ads : data.pages;
    const found = view === "ads"
      ? all.filter((r) => (!account || r.account_name === account) && passes(r, multiFilter))
      : all;
    if (!sort) return found;
    const val = (r: LandingAdRow) => {
      const v = r[sort.key];
      return v === "" ? null : v ?? null;
    };
    // Blanks stay at the bottom whichever way the column is sorted.
    return [...found].sort((a, b) => {
      const x = val(a), y = val(b);
      if (x === null || y === null) return x === y ? 0 : x === null ? 1 : -1;
      const c = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y));
      return sort.dir === "asc" ? c : -c;
    });
  }, [data, view, account, multiFilter, sort]);

  // First click sorts high to low (A to Z for text), the next reverses it.
  const sortTh = (key: SortKey, label: string, extra = "", text = false) => {
    const on = sort?.key === key;
    const first = text ? "asc" : "desc";
    return (
      <th key={key} className={`${extra} ${th}`}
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
            "Ad account": r.account_name ?? "", "Landing page": r.landing_page_path ?? "" }
        : { "Landing page": r.landing_page_path ?? "(no page on file)", "Ads": r.ad_count ?? 0 };
      for (const m of METRICS) out[m.label] = (r[m.key] as number | null) ?? "";
      return out;
    }),
    [rows, view],
  );

  const filtering = view === "ads" && (!!account || !!multiFilter?.rules.some((x) => x.value.trim()));
  const accounts = useMemo(
    () => [...new Set((data?.ads ?? []).map((r) => r.account_name).filter(Boolean))].sort() as string[],
    [data]);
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
          filename={`landing-by-${view}-${from}-to-${to}.csv`}
          disabled={!exportRows.length}
        />
      </SectionHeader>

      <div className="flex flex-wrap items-end gap-3">
        <FilterCell label="Window">
          <select className={filterControlClass} value={range} onChange={(e) => setRange(e.target.value)}>
            {RANGES.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
          </select>
        </FilterCell>
        {range === "custom" && (
          <FilterCell label="From – to">
            <input type="date" aria-label="From" className={filterControlClass} value={custom.from} max={today}
                   onChange={(e) => setCustom((c) => ({ ...c, from: e.target.value }))} />
            <input type="date" aria-label="To" className={filterControlClass} value={custom.to} max={today}
                   onChange={(e) => setCustom((c) => ({ ...c, to: e.target.value }))} />
          </FilterCell>
        )}
        <FilterCell label="Compare to">
          <select className={filterControlClass} value={cmpMode} onChange={(e) => setCmpMode(e.target.value)}>
            {COMPARES.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
          </select>
        </FilterCell>
        {cmpMode === "custom" && (
          <FilterCell label="Comparison starts">
            <input type="date" className={filterControlClass} value={cmpStart} max={today}
                   onChange={(e) => setCmpStart(e.target.value)} />
          </FilterCell>
        )}
        {view === "ads" && (
          <FilterCell label="Ad account">
            <select className={filterControlClass} value={account} onChange={(e) => setAccount(e.target.value)}>
              <option value="">All accounts</option>
              {accounts.map((a) => <option key={a} value={a}>{a}</option>)}
            </select>
          </FilterCell>
        )}
        {sort && (
          <button type="button" className={filterControlClass} onClick={() => setSort(null)}>
            Clear sort
          </button>
        )}
        <div className="text-[12px] text-text-tertiary">
          {from} to {to} (IST){cmpFrom ? ` · compared to ${cmpFrom} to ${cmpTo}` : ""} · rebuilt every hour
        </div>
        <div className="flex items-center gap-3 text-[12px] text-text-tertiary">
          {SRC_KEY.map(([src, label]) => (
            <span key={src} className="flex items-center gap-1">
              <i className={`inline-block h-3 w-3 rounded-sm border border-border-soft ${TINT[src]}`} />{label}
            </span>
          ))}
        </div>
      </div>

      {/* By ad only: a page row has no ad name or id for a rule to read. */}
      {view === "ads" && (
        <MultiFilter applied={multiFilter} onApply={setMultiFilter} fields={FILTER_FIELDS} />
      )}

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
                {view === "ads" && sortTh("account_name", "Ad account", TINT.meta, true)}
                {view === "ads"
                  ? sortTh("landing_page_path", "Landing page", TINT.meta, true)
                  : sortTh("ad_count", "Ads", `text-right ${TINT.meta}`)}
                {METRICS.map((m) => sortTh(m.key, m.label, `text-right ${TINT[m.src]}`))}
              </tr>
            </thead>
            <tbody>
              {!filtering && (
                <tr className="bg-bg-muted font-semibold">
                  <td className={`sticky left-0 z-10 bg-bg-muted ${td}`}>All ads</td>
                  {view === "ads" ? <><td className={`${TINT.meta} ${td}`} /><td className={`${TINT.meta} ${td}`} /></>
                    : <td className={`text-right tabular-nums ${TINT.meta} ${td}`}>{data.ad_count.toLocaleString("en-IN")}</td>}
                  {METRICS.map((m) => (
                    <td key={m.key} className={`text-right tabular-nums ${TINT[m.src]} ${td}`}>
                      {cell(data.totals[m.key] as number | null, m.kind)}
                      {before && <Delta now={data.totals[m.key] as number | null} was={before.totals[m.key] as number | null} kind={m.kind} />}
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
                      <td className={`whitespace-nowrap ${TINT.meta} ${td}`}>{r.account_name ?? "—"}</td>
                      <td title={r.landing_page_path ?? ""} className={`max-w-[280px] truncate ${TINT.meta} ${td}`}>
                        {r.landing_page_path ?? "—"}
                      </td>
                    </>
                  ) : (
                    <>
                      <td title={r.landing_page_path ?? ""} className={`sticky left-0 z-10 max-w-[320px] truncate bg-bg-white ${td}`}>
                        {r.landing_page_path ?? "(no page on file)"}
                      </td>
                      <td className={`text-right tabular-nums ${TINT.meta} ${td}`}>{(r.ad_count ?? 0).toLocaleString("en-IN")}</td>
                    </>
                  )}
                  {METRICS.map((m) => (
                    <td key={m.key} className={`text-right tabular-nums ${TINT[m.src]} ${td}`}>
                      {cell(r[m.key] as number | null, m.kind)}
                      {before && (
                        <Delta now={r[m.key] as number | null} kind={m.kind}
                               was={(beforeRow.get(view === "ads" ? r.ad_id : r.landing_page_path ?? "")?.[m.key] ?? null) as number | null} />
                      )}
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
