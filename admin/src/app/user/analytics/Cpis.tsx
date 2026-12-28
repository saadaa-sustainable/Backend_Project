"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import {
  ApiError,
  CpisMatchedAdRow,
  CpisDailySeriesResponse,
  CpisUtmRow,
  CpisUtmSort,
  CpisUtmWindow,
  fetchCpisDataFreshness,
  fetchCpisMatchedAds,
  fetchCpisSpendTrends,
  fetchCpisDailySeries,
  fetchCpisUtm,
  fetchCpisUntaggedAds,
  type CpisUntaggedAd,
  type CpisDataFreshness,
  type CpisSpendTrendResponse,
} from "@/lib/api";
import { SpendVsOrdersChart } from "./charts/SpendVsOrdersChart";
import { KwikTile } from "./KwikTile";
import { TableSkeleton } from "./TableSkeleton";
import { DateRangePicker } from "@/components/DateRangePicker";
import { SectionHeader, FilterRule, FilterCell, FieldLabel, Segmented, filterControlClass } from "./SectionChrome";
import { CpisLandingPages } from "./CpisLandingPages";
import { fetchCpisUntestedAssets, type ContentPipelineSku, type CpisUntestedAsset } from "@/lib/api";
import { CATEGORICAL_PALETTE } from "@/lib/theme";
import { MarkChevron } from "./Pictograms";
import { ExportButton } from "@/components/ExportButton";
import { fetchAllPages } from "@/lib/fetchAllPages";

// Bumped from 50 -> 500 (2026-09-02) so the KPI strip's client-side
// sums represent the entire matched SKU set, not just the first page.
// Total distinct SKUs across every window stays <100, so a single-page
// fetch is still fast.
// Fetch a smaller first page; the table can load additional SKUs on demand.
const PAGE_SIZE = 250;
const DISPLAY_PAGE_SIZE = 50;



const UTM_WINDOWS: CpisUtmWindow[] = ["7d", "30d", "90d"];
// Sort options exposed in the UI. These still map to columns on the base
// cpis_by_sku_utm table (which the endpoint uses as the driver) -- so
// even though we don't display UTM columns anymore, sorting by
// attributed_units still surfaces the master SKUs with the most orders,
// which is the merchant's natural "top sellers first" default.
const UTM_SORT_OPTIONS: { value: CpisUtmSort; label: string }[] = [
  { value: "attributed_units", label: "Units sold (most first)" },
  { value: "attributed_orders", label: "Orders (most first)" },
  { value: "attributed_revenue", label: "Revenue (highest first)" },
  { value: "ad_spend", label: "Spend on this SKU\u2019s ads (highest first)" },
];

/** Shade for columns whose source no longer refreshes on its own. */
const STALE_COL = "bg-bg-muted";

/** Content columns appended to the table: [header, hover text, field]. */
const CONTENT_COLS: [string, string, keyof ContentPipelineSku][] = [
  ["Briefs", "Graphic briefs raised for this product", "briefs"],
  ["Briefs approved", "Briefs approved", "briefs_approved"],
  ["Videos", "Videos in the content pipeline for this product", "videos"],
  ["Planned", "Videos planned", "videos_planned"],
  ["Shot", "Videos shot", "videos_shot"],
  ["Edited", "Videos edited", "videos_edited"],
  ["Graphics", "Graphics made for this product", "graphics"],
  ["Graphics approved", "Graphics approved", "graphics_approved"],
  ["Live in ads", "Assets of this product running in an ad", "live_in_ads"],
];

/** Columns that come before Untested Video, where the content columns go. */
const PRE_CONTENT = 13;

/** `content`: the content project's counts per product. When given, nine
 *  columns of briefs, videos and graphics are added before the untested columns. */
export function Cpis({ content }: { content?: Record<string, ContentPipelineSku> } = {}) {
  // Single-view CPIS (2026-08-31 simplification per user direction):
  // SKU code as the base, matched against ad_name via word-boundary
  // regex. UTM-based attribution is dropped from this view -- it will
  // return only when we add per-color-variant attribution, since UTM
  // is the only way to distinguish "Black variant of SDCP" from "White
  // variant of SDCP" (ad_name matching is master-SKU-level only).
  return <CpisView content={content} />;
}

/** Money formatting for INR — compact (₹1.2L / ₹3.4Cr) so tiles/columns
 *  stay narrow enough to fit 5+ across without wrapping. */
/** Kept for its call sites but no longer abbreviates -- see fmtINRFull.
 *  Cr / L / K hid the differences these columns exist to compare. */
function fmtINRCompact(n: number | null | undefined): string {
  return fmtINRFull(n);
}

/** Kept for its call sites but no longer abbreviates -- see fmtNumFull. */
function fmtNumCompact(n: number | null | undefined): string {
  return fmtNumFull(n);
}

/** Full-precision Indian-format numbers for wide layouts (drill-down
 *  modal). Uses en-IN locale so 635741 renders as "6,35,741" instead of
 *  "635,741" -- matches Meta Ads Manager's own India-region display. */
function fmtINRFull(n: number | null | undefined): string {
  if (n === null || n === undefined || !isFinite(n)) return "—";
  return `₹${Math.round(n).toLocaleString("en-IN")}`;
}

function fmtNumFull(n: number | null | undefined): string {
  if (n === null || n === undefined || !isFinite(n)) return "—";
  return Math.round(n).toLocaleString("en-IN");
}

/** The table fetches one batch for the visible page; cells only render it. */
function SpendTrendCell({
  trend,
  loading,
}: {
  trend: CpisSpendTrendResponse | undefined;
  loading: boolean;
}) {
  if (loading) {
    return (
      <div className="flex items-center justify-end">
        <div className="h-1 w-16 animate-pulse rounded bg-bg-muted" />
      </div>
    );
  }
  return <SpendTrendSparkline daily={trend?.spend_trend_current} prevTotal={trend?.spend_trend_prev_total} />;
}

/** Inline spend-trend sparkline + % change badge vs. previous period.
 *  Renders a compact `~80×24` SVG so the shape of daily spend reads
 *  clearly even inside a table cell. Colored green when the current-
 *  period total exceeds the previous, red when it drops -- the merchant
 *  can eyeball "spend is rising" without stopping to read numbers. */
function SpendTrendSparkline({
  daily,
  prevTotal,
}: {
  daily: number[] | null | undefined;
  prevTotal: number | null | undefined;
}) {
  if (!daily || daily.length < 2) {
    return <span className="text-text-tertiary">—</span>;
  }
  const currTotal = daily.reduce((a, b) => a + b, 0);
  const pctChange =
    prevTotal !== null && prevTotal !== undefined && prevTotal > 0
      ? ((currTotal - prevTotal) / prevTotal) * 100
      : null;
  const max = Math.max(...daily, 1);
  const w = 72;
  const h = 22;
  const step = daily.length > 1 ? w / (daily.length - 1) : w;
  const pts = daily
    .map((v, i) => `${(i * step).toFixed(2)},${(h - (v / max) * h).toFixed(2)}`)
    .join(" ");
  const stroke =
    pctChange === null
      ? "#57534A"
      : pctChange >= 5
        ? "#2F6B3A"
        : pctChange <= -5
          ? "#C8102E"
          : "#B45309";

  return (
    <div className="flex items-center justify-end gap-2">
      <svg width={w} height={h} viewBox={`0 0 ${w} ${h}`} className="block">
        <polyline points={pts} fill="none" stroke={stroke} strokeWidth={1.5} strokeLinecap="round" strokeLinejoin="round" />
      </svg>
      {pctChange !== null && (
        <span
          className={`font-mono text-[10px] font-semibold ${
            pctChange >= 5
              ? "text-success-text"
              : pctChange <= -5
                ? "text-error-text"
                : "text-warning-text"
          }`}
          title={`Prev period spend: ₹${Math.round(prevTotal ?? 0).toLocaleString("en-IN")}`}
        >
          {pctChange > 0 ? "+" : ""}
          {pctChange.toFixed(0)}%
        </span>
      )}
    </div>
  );
}

/** Category chip — Women (rose) / Men (sky) / Unisex (purple), matching
 *  Saadaa's category conventions from the Apps Script product-listing
 *  sheet (SD = Women, SM = Men, SU = Unisex). */
function CategoryChip({ category }: { category: string }) {
  const cls =
    category === "Women"
      ? "bg-[#F5E4EC] text-[#B02A6B]"
      : category === "Men"
        ? "bg-info-bg text-info-text"
        : "bg-[#EEE9F7] text-[#7C3AED]";
  return (
    <span
      className={`inline-flex whitespace-nowrap items-center rounded-full px-2 py-0.5 text-[11px] font-medium ${cls}`}
    >
      {category}
    </span>
  );
}

/** Required-creatives-per-week cell. Rule: 1 fresh creative per 1L
 *  of weekly ad spend. Colour compares against the backlog (untested
 *  video + graphic) so a merchant sees at a glance whether next
 *  week's requirement is already covered:
 *    required == 0        -> dashed grey (no spend, no cadence needed)
 *    backlog >= required  -> green (covered)
 *    backlog >  0         -> amber (partial cover)
 *    backlog == 0         -> red (nothing queued, will hit dry pipeline) */
function RequiredCreativesCell({
  required,
  weeklySpend,
  backlog,
}: {
  required: number | null | undefined;
  weeklySpend: number | null | undefined;
  backlog: number;
}) {
  if (required === null || required === undefined || required === 0) {
    return <span className="text-text-tertiary">—</span>;
  }
  const covered = backlog >= required;
  const partial = backlog > 0 && backlog < required;
  const cls = covered
    ? "text-success-text font-semibold"
    : partial
      ? "text-warning-text font-semibold"
      : "text-error-text font-semibold";
  const spendTip = weeklySpend
    ? `Weekly spend ≈ ₹${Math.round(weeklySpend).toLocaleString()}. Backlog ${backlog} vs required ${required}.`
    : `Backlog ${backlog} vs required ${required}.`;
  return (
    <span className={cls} title={spendTip}>
      {required}
    </span>
  );
}

/** Idle-count cell. Reads as ordinary ink rather than a warning: idle
 *  proven creative is an opportunity, not a backlog, and colouring it
 *  like one would put two amber columns side by side meaning opposite
 *  things. */
function IdleCell({ n }: { n: number | null | undefined }) {
  if (!n) return <span className="text-text-tertiary">—</span>;
  return <span className="text-text-primary">{n}</span>;
}

/** Untested-count cell -- muted dash for 0/null, amber emphasis for
 *  backlog >= 5 so a merchant can spot SKUs with plenty of unused
 *  creative ready to test. */
function UntestedCell({ n }: { n: number | null | undefined }) {
  if (n === null || n === undefined || n === 0) {
    return <span className="text-text-tertiary">—</span>;
  }
  const emphasized = n >= 5;
  return (
    <span className={emphasized ? "font-semibold text-warning-text" : "text-text-primary"}>
      {n}
    </span>
  );
}

/** Days-of-cover cell — coloured by supply health.
 *  <15d = critical (red), 15-45d = healthy (green), 45-90d = comfortable
 *  (blue), >90d = overstocked (amber).
 *  2026-09-04: these bands are in DAYS, so they moved off the DoQ column
 *  (now a units/day rate) onto Total DOH, which is the days figure. */
function DaysOfCoverCell({ value }: { value: number | null | undefined }) {
  if (value === null || value === undefined) return <span className="text-text-tertiary">—</span>;
  const cls =
    value < 15
      ? "text-error-text"
      : value <= 45
        ? "text-success-text"
        : value <= 90
          ? "text-info-text"
          : "text-warning-text";
  return <span className={cls}>{value.toFixed(0)}d</span>;
}

/** OOS-days cell — pale red pill if there's any stockout in the window,
 *  green if the master SKU was in-stock every day. */
function OosCell({ value, outOf }: { value: number | null | undefined; outOf: number }) {
  if (value === null || value === undefined) return <span className="text-text-tertiary">—</span>;
  const critical = value >= outOf / 2;
  const clean = value === 0;
  const cls = clean
    ? "text-success-text"
    : critical
      ? "text-error-text"
      : "text-warning-text";
  return (
    <span className={cls}>
      {value}
      <span className="text-text-tertiary">/{outOf}</span>
    </span>
  );
}

/** ROAS chip -- displayed as Meta's own decimal-multiplier convention
 *  ("3.5x" not "350%"). The underlying value is Meta's own
 *  action_values.omni_purchase / spend (stored in ad_lifecycle.conv_value
 *  / spend), so this matches what a merchant reads in Ads Manager.
 *
 *  Break points: >= 3.0x green (Meta's typical "winner" threshold),
 *  >= 1.5x blue (profitable at typical margins), >= 1.0x amber
 *  (breaking even on ad spend alone), < 1.0x red (losing money). */
function RoasChip({ roas }: { roas: number | null | undefined }) {
  if (roas === null || roas === undefined) return <span className="text-text-tertiary">—</span>;
  const cls =
    roas >= 3.0
      ? "bg-success-bg text-success-text"
      : roas >= 1.5
        ? "bg-info-bg text-info-text"
        : roas >= 1.0
          ? "bg-warning-bg text-warning-text"
          : "bg-error-bg text-error-text";
  return (
    <span className={`inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-semibold ${cls}`}>
      {roas.toFixed(2)}x
    </span>
  );
}

function CpisView({ content }: { content?: Record<string, ContentPipelineSku> }) {
  // State, not a constant. The three presets that have a pre-computed
  // rollup (cpis_by_sku_utm) set this and CLEAR the dates, so they read
  // the whole-period table the CPIS spec asks for. Every other preset
  // sets explicit dates and goes through cpis_by_sku_daily, which
  // matches spend to orders day by day.
  const [window_, setWindow_] = useState<CpisUtmWindow>("30d");
  const [search, setSearch] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  useEffect(() => {
    const timeout = setTimeout(() => setDebouncedSearch(search), 300);
    return () => clearTimeout(timeout);
  }, [search]);
  // Default false (was true). The row set is now the whole live
  // catalogue, not just SKUs an ad happened to drive -- a SKU with 412
  // units and no ad spend was previously ABSENT, which reads as "we
  // don't sell that" rather than "nothing ran". 74 -> 86 rows on 30d.
  const [onlyMatched, setOnlyMatched] = useState(false);
  const [includeArchived, setIncludeArchived] = useState(false);
  const [sort, setSort] = useState<CpisUtmSort>("attributed_units");
  // Attribution mode toggle:
  //   equal          - ad_spend / cost_per_order / cost_per_unit_sold / roas
  //   value_weighted - ad_spend_vw / cost_per_order_vw / cost_per_unit_sold_vw / roas_vw
  // Value-weighted has its own daily ad/ad-set population; request the mode
  // so units, revenue, sorting and KPI totals stay aligned with its spend.
  const [attributionMode, setAttributionMode] =
    useState<"equal" | "value_weighted">("equal");
  // Spend-source toggle (2026-09-02):
  //   ad_name  - name_matched_spend / name_matched_ads (strict; only
  //              ads whose ad_name contains the SKU code)
  //   utm_id   - utm_matched_spend / utm_matched_ads (broad; any ad
  //              whose id appeared in this SKU's UTM-attributed orders)
  // Both columns come from the same /cpis-utm response -- no refetch.
  const [spendMatchMode, setSpendMatchMode] =
    useState<"ad_name" | "utm_id">("utm_id");
  // Count the matched ads, or the distinct assets those ads run. Same
  // response either way -- no refetch.
  const [level, setLevel] = useState<"ad" | "asset">("ad");
  const byAsset = level === "asset";
  const matchCount = (row: CpisUtmRow) => spendMatchMode === "ad_name"
    ? (byAsset ? row.name_matched_assets : row.name_matched_ads)
    : (byAsset ? row.utm_matched_assets : row.utm_matched_ads);
  const activeCount = (row: CpisUtmRow) => byAsset ? row.active_asset_count : row.active_creative_count;
  const winnerCount = (row: CpisUtmRow) => byAsset ? row.winning_asset_count : row.winning_creative_count;
  // Date range picker -- same pattern as Ads Analyse (2026-09-01):
  // a preset <select> plus two <input type="date"> fields always
  // visible. When both dates are filled, the /cpis-utm endpoint hits
  // the daily-sum path (cpis_by_sku_daily); when empty, falls back to
  // the pre-computed cpis_by_sku_utm rollup for `window_`.
  // Preset keys are the shared DateRangePicker's, the same ones Ads
  // Analyse uses, so the two sections speak one vocabulary.
  const [datePreset, setDatePreset] = useState<string>("last30");
  // Empty by default: "Last 30 Days" resolves to the 30d rollup rather
  // than to an explicit range.
  const [fromDate, setFromDate] = useState<string>("");
  const [toDate, setToDate] = useState<string>("");
  // Data-freshness probe -- fetched once on mount from
  // /cpis-utm/data-freshness. Used to (a) cap the picker's `to_date`
  // default to whichever underlying table is stalest (Meta insights
  // and Shopify orders drift at different rates), and (b) show a
  // "Data through <date>" indicator so the merchant sees the freshness
  // at a glance instead of picking a range that ends in empty days.
  const [freshness, setFreshness] = useState<CpisDataFreshness | null>(null);
  const [freshnessReady, setFreshnessReady] = useState(false);
  const datesTouchedRef = useRef(false);
  useEffect(() => {
    let cancelled = false;
    fetchCpisDataFreshness()
      .then((f) => {
        if (cancelled) return;
        setFreshness(f);
        // No longer auto-fills the dates. The default preset is now
        // "Last 30 Days", which resolves to the 30d ROLLUP and wants
        // fromDate/toDate empty; writing a range here would silently
        // push the default onto the day-matched path instead.
        //
        // max_daily_day is still the anchor every preset resolves
        // against -- the freshest day for which BOTH Meta spend and
        // Shopify orders exist. Presets must not run off the clock:
        // data lags a few days, so a "Last 7 Days" anchored on today
        // covers one populated day and looks broken.
      })
      .catch(() => {
        /* silent: leave the naive today-based defaults if probe fails */
      })
      .finally(() => !cancelled && setFreshnessReady(true));
    return () => {
      cancelled = true;
    };
  }, []);
  // Collapse toggles for each of the three analytics blocks (KPI strip,
  // main table). Default: everything open. Merchant
  // can fold anything they don't need so the section stops eating scroll.
  const [openKpi, setOpenKpi] = useState(true);
  const [openTable, setOpenTable] = useState(true);
  // Row-click drilldown -- opens the ads modal for the clicked master
  // SKU showing every name-matched ad's status / category / spend /
  // ROAS / cost-per-NCP. Row includes the product_name so the modal
  // header can show something readable.
  const [untestedFor, setUntestedFor] = useState<{ sku: string; name: string | null; media: "video" | "graphic" } | null>(null);
  const [drilldownSku, setDrilldownSku] = useState<{
    master_sku: string;
    product_name: string | null;
  } | null>(null);

  const [rows, setRows] = useState<CpisUtmRow[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(0);
  // Reconciliation totals for the picked window -- fed into the KPI
  // strip so the fractional "Ad spend" tile can show the honest Meta
  // total (not just the paginated row sum).
  const [metaTotalSpend, setMetaTotalSpend] = useState<number | null>(null);
  const [attributedSpend, setAttributedSpend] = useState<number | null>(null);
  const [spendThrough, setSpendThrough] = useState<string | null>(null);
  const [attributedOrders, setAttributedOrders] = useState<number | null>(null);
  const [untetheredSpend, setUntetheredSpend] = useState<number | null>(null);
  const [dailySeries, setDailySeries] = useState<CpisDailySeriesResponse | null>(null);
  // Why the untethered slice is untethered -- printed in the Ad spend
  // tile's info tooltip so the percentage is a diagnosis, not a mystery.
  const [untetheredParts, setUntetheredParts] = useState<{
    adUnknown: number | null; lag: number | null; noConversion: number | null;
  }>({ adUnknown: null, lag: null, noConversion: null });
  // How the spend was placed and how many Meta orders name their ad.
  const [placement, setPlacement] = useState<CpisPlacement | null>(null);
  const [settledKey, setSettledKey] = useState<string | null>(null);
  const [loadedFiltersKey, setLoadedFiltersKey] = useState<string | null>(null);
  const [loadedRangeKey, setLoadedRangeKey] = useState<string | null>(null);
  const [loadingMoreKey, setLoadingMoreKey] = useState<string | null>(null);
  const [requestError, setRequestError] = useState<{ key: string; message: string } | null>(null);
  const requestVersionRef = useRef(0);

  const filters = useMemo(
    () =>
      fromDate && toDate
        ? { attribution_mode: attributionMode, from_date: fromDate, to_date: toDate, search: debouncedSearch || undefined, only_matched: onlyMatched, include_archived: includeArchived, sort }
        : { attribution_mode: attributionMode, window: window_, search: debouncedSearch || undefined, only_matched: onlyMatched, include_archived: includeArchived, sort },
    [fromDate, toDate, window_, debouncedSearch, onlyMatched, includeArchived, sort, attributionMode],
  );
  const filtersKey = JSON.stringify(filters);
  const rangeKey = JSON.stringify([attributionMode, ...(fromDate && toDate ? [fromDate, toDate] : [window_])]);
  const loading = !freshnessReady || settledKey !== filtersKey;
  const loadingMore = loadingMoreKey === filtersKey;
  const error = requestError?.key === filtersKey ? requestError.message : null;
  const hasCurrentRange = loadedRangeKey === rangeKey;
  const showingPreviousResults = hasCurrentRange && loadedFiltersKey !== filtersKey;

  useEffect(() => {
    if (!freshnessReady) return;
    let cancelled = false;
    requestVersionRef.current += 1;
    fetchCpisUtm({ ...filters, limit: PAGE_SIZE, offset: 0 })
      .then((res) => {
        if (cancelled) return;
        setRows(res.rows);
        setTotal(res.total);
        setPage(0);
        setLoadingMoreKey(null);
        setLoadedFiltersKey(filtersKey);
        setLoadedRangeKey(rangeKey);
        setRequestError(null);
        setMetaTotalSpend(res.meta_total_spend);
        setAttributedSpend(res.attributed_spend);
        // Its own request: the series is one row per day for the whole
        // account, not per SKU, so it does not belong in the paginated
        // response and must not make the table wait on it.
        fetchCpisDailySeries({
          attribution_mode: attributionMode,
          window: filters.window,
          from_date: filters.from_date,
          to_date: filters.to_date,
        })
          .then((sr) => !cancelled && setDailySeries(sr))
          .catch(() => !cancelled && setDailySeries(null));
        setUntetheredSpend(res.untethered_spend);
        setSpendThrough(res.spend_through);
        setAttributedOrders(res.attributed_orders_distinct);
        setPlacement(res.meta_orders == null ? null : {
          direct: res.spend_direct ?? 0,
          shared: res.spend_shared ?? 0,
          fallback: res.spend_fallback ?? 0,
          metaOrders: res.meta_orders,
          identified: res.meta_orders_identified ?? 0,
          unidentifiedRevenue: res.meta_revenue_unidentified ?? 0,
          paidRevenue: res.paid_revenue ?? null,
          totalRevenue: res.total_revenue ?? null,
          routes: res.product_routes ?? [],
        });
        setUntetheredParts({
          adUnknown: res.untethered_ad_unknown,
          lag: res.untethered_lag,
          noConversion: res.untethered_no_conversion,
        });
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setRequestError({ key: filtersKey, message: err instanceof ApiError ? err.message : "Could not reach the FastAPI backend." });
      })
      .finally(() => !cancelled && setSettledKey(filtersKey));
    return () => {
      cancelled = true;
      requestVersionRef.current += 1;
    };
  }, [filters, filtersKey, rangeKey, freshnessReady, attributionMode]);

  async function loadMore() {
    if (loading || loadingMore || showingPreviousResults) return;
    const version = requestVersionRef.current;
    setLoadingMoreKey(filtersKey);
    try {
      const res = await fetchCpisUtm({ ...filters, limit: PAGE_SIZE, offset: rows.length });
      if (version !== requestVersionRef.current) return;
      setRows((prev) => [...prev, ...res.rows]);
    } catch (err) {
      if (version !== requestVersionRef.current) return;
      setRequestError({ key: filtersKey, message: err instanceof ApiError ? err.message : "Could not load more rows." });
    } finally {
      if (version === requestVersionRef.current) setLoadingMoreKey(null);
    }
  }

  const pageCount = Math.max(1, Math.ceil(rows.length / DISPLAY_PAGE_SIZE));
  const visiblePage = Math.min(page, pageCount - 1);
  const displayedRows = useMemo(
    () => rows.slice(visiblePage * DISPLAY_PAGE_SIZE, (visiblePage + 1) * DISPLAY_PAGE_SIZE),
    [rows, visiblePage],
  );
  const displayedSkus = useMemo(() => displayedRows.map((row) => row.master_sku), [displayedRows]);
  const trendFrom = fromDate && toDate ? fromDate : undefined;
  const trendTo = fromDate && toDate ? toDate : undefined;
  const trendKey = JSON.stringify([window_, trendFrom, trendTo, displayedSkus]);
  const [trends, setTrends] = useState<{ key: string; rows: Record<string, CpisSpendTrendResponse> } | null>(null);
  const currentTrends = trends?.key === trendKey ? trends.rows : null;

  /** One CSV row: the table's columns, in the table's order, under the
   *  table's headings. The API row carries about twice as many fields,
   *  and exporting it whole put columns in the file the page never shows.
   *  Keep in step with the <thead> below. Figures are left as plain
   *  numbers so the file sorts and sums. */
  const exportRow = (row: CpisUtmRow): Record<string, unknown> => {
    const byName = spendMatchMode === "ad_name";
    const eq = attributionMode === "equal";
    const trend = currentTrends?.[row.master_sku];
    const trendNow = trend?.spend_trend_current?.reduce((a, b) => a + b, 0);
    const out: [string, unknown][] = [
      ["SKU Code", row.master_sku], ["Product", row.product_name], ["Category", row.category],
      ["Selling Price", row.selling_price], ["COGS", row.cogs], ["Gross Margin %", row.gross_margin_pct],
      ["Contribution", row.contribution_margin], ["LOG & RTN", row.logistics_return],
      ["Variants", row.variant_count], ["In-Stock", row.available_variant_count],
      [`Match ${byAsset ? "Assets" : "Ads"} (${byName ? "name" : "id"})`, matchCount(row)],
      [byAsset ? "Active Assets" : "Active", activeCount(row)], [byAsset ? "Winner Assets" : "Winners", winnerCount(row)],
      ...(content ? CONTENT_COLS.map(([h, , k]): [string, unknown] => [h, content[row.master_sku]?.[k]]) : []),
      ["Untested Video", row.untested_video_ct], ["Untested Graphic", row.untested_graphic_ct], ["Untested Influencer", null],
      ["Idle Video", row.tested_idle_video_ct], ["Idle Graphic", row.tested_idle_graphic_ct], ["Idle Influencer", row.tested_idle_influencer_ct],
      ...(content ? [] : [["Req. Creatives/wk", row.required_creatives_per_week] as [string, unknown]]),
      ["Spend/Day", row.active_spend_per_day],
      // Loaded only for the rows on screen, so blank for the rest of an "all rows" export.
      ["Spend Trend %", trendNow != null && trend?.spend_trend_prev_total ? Math.round(((trendNow - trend.spend_trend_prev_total) / trend.spend_trend_prev_total) * 1000) / 10 : null],
      ...(byName ? [["Spend (named ads)", row.name_matched_spend] as [string, unknown]] : []),
      [`NCP (${byName ? "name" : "id"})`, byName ? row.name_matched_ncp : row.utm_matched_ncp],
      ["ROAS", row.name_matched_roas_lifetime], ["Return %", row.return_rate_pct], ["Net ROAS", row.net_roas], ["NC ROAS", row.name_matched_nc_roas],
      ["Ad Spend", eq ? row.ad_spend : row.ad_spend_vw], ["Orders", row.attributed_orders], ["Order Value", row.order_revenue],
      ["Total Items", row.order_units], ["Avg Order Value", row.lc_avg_order_value], ["Cost / Order", eq ? row.cost_per_order : row.cost_per_order_vw],
      ["Units Sold", row.attributed_units], ["Paid Sales", row.attributed_revenue], ["Total Sales", row.total_revenue],
      ["Avg Price", row.avg_selling_price], ["Units / Order", row.lc_avg_qty_per_order], ["Cost / Unit", eq ? row.cost_per_unit_sold : row.cost_per_unit_sold_vw],
      ["Ad Cost %", eq ? row.acos : row.acos_vw], ["Return on Spend", eq ? row.roas : row.roas_vw],
      ["Break-even Cost", row.break_even_cpis], ["Profit / Unit", eq ? row.headroom : row.headroom_vw],
      ["Other Sales", row.halo_revenue], ["Other Units", row.halo_units], ["Mixed Orders", row.halo_orders], ["Other Spend", row.halo_spend],
      ["Rides Along %", row.halo_sale_pct], ["Pipeline Avail", row.pipeline_avail_to_test],
      ["Units in Stock", row.units_in_stock], ["Var In-Stock %", row.variant_in_stock_rate], ["Size In-Stock %", row.size_in_stock_rate],
      ["IP DOQ (manual)", row.ip_doq], ["Total DOH", row.total_doh], ["OOS %", row.oos_pct], ["Replenish (manual)", row.tentative_replenish_date],
      ["DoQ", row.daily_order_qty], ["OOS 30d", row.oos_days_30],
    ];
    return Object.fromEntries(out);
  };

  useEffect(() => {
    if (!openTable || loading || showingPreviousResults || !hasCurrentRange || displayedSkus.length === 0) return;
    let cancelled = false;
    fetchCpisSpendTrends(displayedSkus, window_, trendFrom, trendTo)
      .then((res) => {
        if (cancelled) return;
        setTrends({ key: trendKey, rows: Object.fromEntries(res.rows.map((row) => [row.master_sku, row])) });
      })
      .catch(() => {
        if (!cancelled) setTrends({ key: trendKey, rows: {} });
      });
    return () => {
      cancelled = true;
    };
  }, [displayedSkus, window_, trendFrom, trendTo, trendKey, openTable, loading, showingPreviousResults, hasCurrentRange]);

  return (
    <>
      {/* The paragraph that stood here -- the SKU-prefix key, the
          word-boundary regex, the note about UTM attribution being
          reserved for the colour drill-down -- moved to Help, article
          "cpis-match", reachable from the ? on this title. It was four
          lines of standing text above the controls, read once. */}
      <SectionHeader title="CPIS" helpId="cpis-match">
        <div className="flex items-center gap-1.5">
          <FieldLabel className="!inline">Level</FieldLabel>
          <Segmented
            options={[
              { value: "ad", label: "Ad", title: "The Match, Active and Winners columns count ads." },
              { value: "asset", label: "Asset",
                title: "The Match, Active and Winners columns count the distinct assets those ads run. "
                  + "Several ads of one asset count once. An ad with no mapped asset is not counted." },
            ]}
            value={level}
            onChange={(v) => setLevel(v as typeof level)}
          />
        </div>
        {/* Attribution mode selects its own population and cached response. */}
        <div className="flex items-center gap-1.5">
          <FieldLabel className="!inline">Spend</FieldLabel>
          <Segmented
            options={[
              { value: "ad_name", label: "Ads that name it",
                title: "Money spent on ads that have this product's code in their name.\n\n"
                  + "We look at the ad's name, not at what it sold. So an ad that sold this "
                  + "product without naming it counts as nothing here, and an ad naming two "
                  + "products is counted in full for both.\n\n"
                  + "Because of that, DO NOT ADD THESE UP — the total would be more than "
                  + "you actually spent. Use this to look at one product's own ads." },
              { value: "utm_id", label: "Its share of spend",
                title: attributionMode === "value_weighted"
                  ? "Each day's ad or ad-set spend is split by product revenue. A SKU generating 74.07% of the entity's revenue receives 74.07% of its spend. CPIS is that spend divided by the SKU's units. Spend with no eligible revenue stays unattributed."
                  : "This product's slice of the money behind the orders it sold in.\n\n"
                  + "Say an ad cost ₹1,000 and led to 10 orders. That is ₹100 per "
                  + "order. If one of those orders came to ₹600 and this product was "
                  + "₹300 of it — half — then this product takes ₹50.\n\n"
                  + "Each allocated rupee is counted once. Spend without eligible sales remains unattributed. "
                  + "Use this to decide how to split the budget." },
            ]}
            value={spendMatchMode}
            onChange={(v) => setSpendMatchMode(v as typeof spendMatchMode)}
          />
        </div>
        <div className="flex items-center gap-1.5">
          <FieldLabel className="!inline">Split</FieldLabel>
          <Segmented
            options={[
              { value: "equal", label: "Equal / order",
                title: "Ad spend split equally across all orders the ad drove, then within each order by line-item revenue" },
              { value: "value_weighted", label: "Value-weighted",
                title: "Each day's ad or ad-set spend × this SKU's product revenue ÷ total product revenue attributed to that entity that day. CPIS = allocated spend ÷ units sold. Date ranges sum daily allocations." },
            ]}
            value={attributionMode}
            onChange={(v) => setAttributionMode(v as typeof attributionMode)}
          />
        </div>
      </SectionHeader>

      {/* One rule of labelled cells. Was a bordered box of eleven
          controls in four shapes -- a picker, two badges, a text input,
          two checkboxes, a select and two segmented pairs -- which
          wrapped to two rows at this width. The two segmented pairs
          moved to the title (they reframe, they do not filter), the two
          badges became the date cell's own caption and basis line, and
          the checkboxes moved behind More filters, which is where
          options that are off by default belong. */}
      <FilterRule
        extraCount={(onlyMatched ? 1 : 0) + (includeArchived ? 1 : 0)}
        extra={
          <>
            <label
              className="flex items-center gap-2 text-[13px] text-text-primary"
              title="Off by default: every SKU you actually sell is listed, and one no ad drove simply shows zero spend and zero attributed orders. Tick this to narrow to SKUs with at least one attributed order in the window."
            >
              <input type="checkbox" checked={onlyMatched} onChange={(e) => setOnlyMatched(e.target.checked)} />
              Only SKUs with attributed orders
            </label>
            <label
              className="flex items-center gap-2 text-[13px] text-text-primary"
              title="Archived SKUs: zero stock, no active listing, and nothing sold in the last 30 days. Around 11 of the 97 master SKUs. Hidden by default because they are dead rows, not gaps."
            >
              <input type="checkbox" checked={includeArchived} onChange={(e) => setIncludeArchived(e.target.checked)} />
              Include archived
            </label>
          </>
        }
        actions={
          <>
            <span className="text-[11.5px] text-text-tertiary tabular-nums">{total.toLocaleString()} SKUs</span>
            <ExportButton
              rows={rows.map(exportRow)}
              filename="cpis"
              window={fromDate && toDate ? `${fromDate}_${toDate}` : window_}
              disabled={loading || showingPreviousResults || search !== debouncedSearch || !hasCurrentRange || !rows.length}
              totalRows={total}
              fetchAll={() => fetchAllPages<Record<string, unknown>>(
                async (offset, limit) => {
                  const res = await fetchCpisUtm({ ...filters, limit, offset });
                  return { rows: res.rows.map(exportRow), total: res.total };
                })}
            />
          </>
        }
      >
        <FilterCell label="Date range">
          {/* The three presets that have a pre-computed rollup set
              `window_` and CLEAR the dates: those read cpis_by_sku_utm,
              which sums spend over the WHOLE period, as the CPIS spec
              asks. Every other preset hands over explicit dates and goes
              through cpis_by_sku_daily, which matches spend to orders day
              by day -- the one deviation from the spec still on the page,
              and now confined to the presets that have no alternative. */}
          <DateRangePicker
            value={{ from: fromDate, to: toDate }}
            preset={datePreset}
            anchor={freshness?.max_daily_day ?? freshness?.max_meta_day ?? null}
            bare
            align="left"
            onApply={(r, pk) => {
              datesTouchedRef.current = true;
              setDatePreset(pk);
              const rollup: Record<string, CpisUtmWindow> = {
                last7: "7d", last30: "30d", last90: "90d",
              };
              if (rollup[pk]) {
                setWindow_(rollup[pk]);
                setFromDate("");
                setToDate("");
              } else {
                setFromDate(r.from);
                setToDate(r.to);
              }
            }}
          />
          {/* The two badges that floated beside the picker say things
              about the window, so they are the window's own caption. */}
          {freshness && (
            <span className="mt-1 text-[11px] text-text-tertiary tabular-nums"
              title={
                `Meta insights through ${freshness.max_meta_day ?? "-"}` +
                ` · Shopify orders through ${freshness.max_orders_day ?? "-"}` +
                ` · cpis_by_sku_daily through ${freshness.max_daily_day ?? "-"}`
              }
            >
              data through {freshness.max_daily_day ?? freshness.max_meta_day ?? "?"}
              {fromDate && toDate ? " · day-by-day" : ""}
            </span>
          )}
        </FilterCell>

        <FilterCell label="Master SKU" className="w-48" htmlFor="cpis-sku-search">
          <input
            id="cpis-sku-search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search…"
            className={filterControlClass}
          />
        </FilterCell>

        <FilterCell label="Sort by" className="w-52" htmlFor="cpis-sort">
          <select
            id="cpis-sort"
            value={sort}
            onChange={(e) => setSort(e.target.value as CpisUtmSort)}
            className={filterControlClass}
          >
            {UTM_SORT_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>{o.label}</option>
            ))}
          </select>
        </FilterCell>
      </FilterRule>

      {/* Collapsible KPI strip. */}
      <CollapsibleSection
        title="Aggregate KPIs"
        subtitle="Sum of name-matched metrics across every SKU in view"
        open={openKpi}
        onToggle={() => setOpenKpi((v) => !v)}
      >
        {hasCurrentRange && dailySeries && dailySeries.points.length > 1 && (
          <div className="mb-3 border-b border-border-primary pb-3">
            <div className="mb-1 text-[11px] font-semibold uppercase tracking-wider text-text-secondary">
              Spend and orders, day by day
            </div>
            <SpendVsOrdersChart
              points={dailySeries.points}
              maxSpend={dailySeries.max_spend}
              maxOrders={dailySeries.max_orders}
              truncatedTo={dailySeries.truncated_to}
            />
          </div>
        )}
        {hasCurrentRange && rows.length > 0 && (
          <CpisKpiStrip
            rows={rows}
            spendMatchMode={spendMatchMode}
            metaTotalSpend={metaTotalSpend}
            attributedSpend={attributedSpend}
            untetheredSpend={untetheredSpend}
            untetheredParts={untetheredParts}
            placement={placement}
            dayMatched={attributionMode === "value_weighted" || Boolean(fromDate && toDate)}
            /* The day the spend figure actually reaches, not the day
               the user asked for. Meta lands insights in arrears, so a
               window ending today is summed only to yesterday, and
               printing the requested end beside it is what makes a
               correct total read as a shortfall against Ads Manager. */
            attributedOrders={attributedOrders}
            windowLabel={
              fromDate && toDate
                ? `${fromDate} → ${spendThrough ?? toDate}`
                : `Last ${window_}`
            }
          />
        )}
        {hasCurrentRange && rows.length > 0 && spendMatchMode === "utm_id" && (
          <UntaggedAds key={`${window_}|${fromDate}|${toDate}`}
            window={window_} fromDate={fromDate} toDate={toDate} />
        )}
      </CollapsibleSection>

      {/* Collapsible "Analytics table" block. Wraps the filter bar +
          main SKU-level table so the merchant can fold the whole
          scrolling grid away when they only care about the top
          summary cards above. Toggled independently from KPI /
          the table. */}
      <CollapsibleSection
        title="Analytics table"
        subtitle={`${total.toLocaleString()} SKUs, filterable + sortable`}
        open={openTable}
        onToggle={() => setOpenTable((v) => !v)}
      >

      {error && <div className="rounded-md border border-error-mid bg-error-bg p-3 text-sm text-error-text">{error}</div>}
      {hasCurrentRange && (loading || search !== debouncedSearch || showingPreviousResults) && (
        <p role="status" className="px-1 py-2 text-xs text-text-secondary">
          {loading || search !== debouncedSearch ? "Updating results…" : "Showing the previous results while the latest request is unavailable."}
        </p>
      )}
      {!hasCurrentRange && loading ? (
        <TableSkeleton rows={12} columns={16} showKpis />
      ) : hasCurrentRange ? (
        <div className="overflow-x-auto rounded-lg border border-border-primary bg-white shadow-sm">
          {/* min-w on the table forces the 23-column layout to overflow
              its parent so the outer overflow-x-auto shows a scrollbar
              instead of the browser squeezing every cell narrow enough
              to fit -- which produced "SGRY" for "CATEGORY" and made all
              DoQ pills unreadable. Headers get whitespace-nowrap for the
              same reason. */}
          <table className="w-max min-w-full text-left text-sm">
            <thead>
              {/* Kwikengage Campaigns-table pattern: uppercase small
                  labels with wide tracking, sitting on top of a hairline
                  bottom border. */}
              {/* Column groups (2026-08-31 simplified per user direction:
                  UTM columns removed — they'll come back only for the
                  per-color-variant drill-down). Order:
                    [PRODUCT] identity + price + variant counts (sticky
                      first two cols so they stay in view horizontally)
                    [NAME-MATCHED] primary attribution signal
                    [INVENTORY] units_in_stock
                  Colored top-border on the first col of each group is
                  kwikengage's column-grouping treatment. */}
              {/* Group row. The three last-click tiers answer three
                  different questions and the column names alone did not
                  say which: "Orders" and "Units Sold" sit four columns
                  apart and count different things. Naming the tiers is
                  the cheapest way to stop a reader adding a whole-order
                  number to a per-product one.

                  The leading span follows the mode toggle, because
                  "Spend (named ads)" only renders in ad_name mode. If
                  this count ever drifts the row will visibly misalign
                  against the header below it. */}
              <tr className="whitespace-nowrap text-[9px] font-semibold uppercase tracking-[0.12em] text-text-tertiary">
                {/* NOT sticky. As a sticky left-0 cell it spanned 27
                    columns with a white background, so once the table
                    was scrolled it sat on top of the three labels and
                    painted them out. */}
                {content ? (
                  <>
                    <th colSpan={PRE_CONTENT} />
                    <th colSpan={CONTENT_COLS.length} className="border-l border-border-soft px-3 pt-2 text-center text-text-secondary">
                      Content pipeline
                    </th>
                    <th colSpan={(spendMatchMode === "ad_name" ? 28 : 27) - PRE_CONTENT - 1} className="border-l border-border-soft" />
                  </>
                ) : <th colSpan={spendMatchMode === "ad_name" ? 28 : 27} />}
                <th colSpan={6} className="border-l border-border-soft px-3 pt-2 text-center text-text-secondary">
                  Whole orders
                </th>
                <th colSpan={10} className="border-l border-border-soft px-3 pt-2 text-center text-text-secondary">
                  This product only
                </th>
                <th colSpan={5} className="border-l border-border-soft px-3 pt-2 text-center text-text-secondary">
                  Other products in those orders
                </th>
                <th colSpan={10} />
              </tr>
              <tr className="whitespace-nowrap border-b border-border-primary text-[10px] font-semibold uppercase tracking-wider text-text-tertiary">
                {/* PRODUCT group (sticky). SKU Code is pinned to a
                    fixed w-[110px] so its right edge lines up EXACTLY
                    with Product's left-[110px] sticky offset -- without
                    the explicit width the SKU column was ~90px wide and
                    the 20px gap let non-sticky columns peek through
                    while horizontally scrolling. */}
                <th className="sticky left-0 z-10 w-[110px] min-w-[110px] bg-white px-4 py-3">SKU Code</th>
                <th className="sticky left-[110px] z-10 bg-white px-3 py-3" title="Shopify productType (with 'price test' / combo / bedsheet variants excluded)">Product</th>
                <th className="px-3 py-3">Category</th>
                {/* Cost model from ops sheet (2026-09-03): fixed-%
                    against Selling Price. COGS = SP×35%, Gross Margin
                    = 65%, LOG&RTN = SP×10%, Contribution = SP×55%.
                    2026-09-04: Selling Price moved off MapleMonk/BigQuery
                    onto Shopify. The separate "Price" range column that
                    used to sit here was dropped in the same pass -- once
                    both read products.variants[].price it was showing
                    the same number twice. price_min/price_max are still
                    on the API row, so the full ladder is in the CSV
                    export for anyone who needs the spread. */}
                <th className="border-l border-border-soft px-3 py-3 text-right"
                    title="Selling Price — top of the Shopify variant price ladder (max of products.variants[].price). Drives COGS, Gross Margin, Contribution and LOG&RTN.">Selling Price</th>
                <th className="px-3 py-3 text-right"
                    title="COGS = Selling Price × 35%. An ops-sheet assumption applied to every SKU, not a measured per-SKU cost.">COGS</th>
                <th className="px-3 py-3 text-right"
                    title="Gross Margin = Selling Price − COGS = 65% under the sheet's fixed-rate model. A model constant, so it reads 65% on every SKU.">Gross Margin %</th>
                <th className="px-3 py-3 text-right"
                    title="Contribution Margin = Selling Price − COGS − LOG&amp;RTN = 55% of Selling Price.">Contribution</th>
                <th className="px-3 py-3 text-right"
                    title="Logistics &amp; Return = Selling Price × 10% (ops-sheet assumption).">LOG &amp; RTN</th>
                <th className="px-3 py-3 text-right" title="Distinct variant SKUs (size × color permutations)">Variants</th>
                <th className="px-3 py-3 text-right" title="Variant SKUs with inventoryQuantity > 0">In-Stock</th>
                {/* NAME-MATCHED group -- 2026-08-31: values are now
                    WINDOWED via raw_dump_meta insights (was previously
                    lifetime from ad_lifecycle). NCP is a proportional
                    approximation since ad_lifecycle only stores lifetime
                    NCP per ad. */}
                <th
                  className="border-l border-border-soft px-3 py-3 text-right"
                  title={
                    (byAsset ? "Distinct assets run by: " : "")
                    + (spendMatchMode === "ad_name"
                      ? "Ads whose ad_name contains this SKU code (word-boundary regex). Strict."
                      : "Ads whose id appeared in this SKU's UTM-attributed orders (order.utm_content -> ad_id). Broad.")
                  }
                >
                  {byAsset ? "Match Assets" : "Match Ads"}
                  <span className="ml-1 text-[10px] text-text-tertiary">
                    ({spendMatchMode === "ad_name" ? "name" : "id"})
                  </span>
                </th>
                <th className="px-3 py-3 text-right" title={byAsset ? "Distinct assets with an active name-matched ad." : "Active name-matched ads (ad_effective_status = ACTIVE). Signals how much creative is currently spending on this SKU family."}>{byAsset ? "Active Assets" : "Active"}</th>
                <th className="px-3 py-3 text-right" title={byAsset ? "Distinct assets with an active ad categorised as Winner or Incremental Winner." : "Active ads categorised as Winner or Incremental Winner. Direct signal for 'creative worth scaling right now'."}>{byAsset ? "Winner Assets" : "Winners"}</th>
                {/* Untested-asset backlog per media -- lets a merchant see
                    which SKUs have inventory ready to test. Bulk source:
                    the three CTD content register tables. Influencer is
                    always 0 per SKU (SIF nomenclature carries no product
                    code) -- kept as a column so the schema stays stable
                    if we route influencer -> SKU via a different signal
                    later. */}
                {content && CONTENT_COLS.map(([h, title], i) => (
                  <th key={h} title={title} className={`px-3 py-3 text-right ${i === 0 ? "border-l border-border-soft" : ""}`}>{h}</th>
                ))}
                <th className="border-l border-border-soft px-3 py-3 text-right"
                    title="Videos briefed and produced but never run in a Meta ad. Grouped to this SKU via the planning-nomenclature prefix.">
                  Untested<br />Video
                </th>
                <th className="px-3 py-3 text-right"
                    title="Graphics with computed_is_tested = false. Grouped to this SKU via the pre-populated product column (falls back to nomenclature prefix).">
                  Untested<br />Graphic
                </th>
                <th className="px-3 py-3 text-right"
                    title="Influencer posts never run in an ad. Always 0 per SKU: SIF-<n>-P<n> nomenclature carries no product code, so an UNTESTED post cannot be tied to a SKU — there is no ad to read one from. The Untested Assets → Influencer tab has the flat list.">
                  Untested<br />Influencer
                </th>
                {/* The mirror of the three columns to the left: not
                    "never tried" but "worked once, not running now".
                    SKU is read off the ad the asset ran under, so
                    influencer has a real count here. */}
                <th className="border-l border-border-soft px-3 py-3 text-right"
                    title="Videos that HAVE run in a Meta ad but whose ads spent nothing in the picked window. Proven creative sitting idle — the first place to look before briefing something new.">
                  Idle<br />Video
                </th>
                <th className="px-3 py-3 text-right"
                    title="Graphics that have run but spent nothing in the picked window.">
                  Idle<br />Graphic
                </th>
                <th className="px-3 py-3 text-right"
                    title="Influencer posts that have run but spent nothing in the picked window. This column CAN be attributed to a SKU where the untested one cannot: a tested post has an ad, and the ad name carries the SKU.">
                  Idle<br />Influencer
                </th>
                {/* Not on the standalone dashboard (`content` given): removed there by request. */}
                {!content && (
                  <th className="border-l border-border-soft px-3 py-3 text-right"
                      title="Creative-testing cadence rule: 1 new creative per week per 1L of weekly ad spend. So a SKU burning 5L / week needs 5 fresh tests. Derived from windowed name-matched spend normalised to a 7-day rate. Compare against the two Untested columns to the left to see if the backlog covers next week's requirement.">
                    Req.<br />Creatives/wk
                  </th>
                )}
                <th className="px-3 py-3 text-right" title="Current daily burn: spend on ads named for this product over the last 7 days with data, divided by 7. Paused ads count for the days they ran. Ads with no product code in their name are not included.">Spend/Day</th>
                <th className="px-3 py-3 text-right" title="Daily spend sparkline for the picked window + % change vs. the previous same-length period. Green ≥ +5%, amber ±5%, red ≤ -5%.">Spend Trend</th>
                {/* Named-ad spend only. In utm_id mode this cell used to
                    render `ad_spend` -- the very same number as LC Ad
                    Spend further right, under a second name. Two columns
                    showing one figure and calling it two things is worse
                    than one column, so the duplicate is gone. Named-ad
                    spend is a genuinely different figure and appears
                    nowhere else on the row, so it stays. */}
                {spendMatchMode === "ad_name" && (
                  <th
                    className="px-3 py-3 text-right"
                    title={"Money spent on ads with this product's code in their name, over the "
                      + "dates you picked. Do not add this column up — an ad naming two "
                      + "products is counted for both."}
                  >
                    Spend (named ads)
                  </th>
                )}
                <th
                  className="px-3 py-3 text-right"
                  title={
                    spendMatchMode === "ad_name"
                      ? "SUM of windowed NCP for name-matched ads."
                      : "SUM of windowed NCP for UTM-matched ads."
                  }
                >
                  NCP
                  <span className="ml-1 text-[10px] text-text-tertiary">
                    ({spendMatchMode === "ad_name" ? "name" : "id"})
                  </span>
                </th>
                <th className="px-3 py-3 text-right" title="Windowed ROAS: conv_value / spend for name-matched ads within the picked date range">ROAS</th>
                <th className="px-3 py-3 text-right"
                    title="Return % from MapleMonk's consolidated returns table (BQ). units_returned / units_ordered for orders placed in the picked window. Amber >= 20%, red >= 30%.">
                  Return %
                </th>
                <th className="px-3 py-3 text-right"
                    title="Net ROAS: gross ROAS discounted by return rate. attributed_revenue × (1 − return_rate/100) ÷ ad_spend. Amber <= 2×, red <= 1.5×.">
                  Net ROAS
                </th>
                <th className="px-3 py-3 text-right" title="New-customer ROAS approximation: (windowed NCP × AOV of last-click orders) / windowed spend. Meta's actions[first_time_customer_purchase] would be more accurate but isn't exposed as a flat column.">NC ROAS</th>
                {/* LAST-CLICK group, in three tiers.
                    ORDER LEVEL asks what a whole order cost and was
                    worth. UNIT LEVEL asks the same of one unit of THIS
                    SKU. HALO is the rest of the basket. The columns used
                    to interleave the three, so Cost/Order sat beside
                    Cost/Unit with nothing saying they divide different
                    denominators. */}
                <th className="border-l border-border-soft px-3 py-3 text-right" title={
                  attributionMode === "equal"
                    ? "Equal-per-order allocation: ad spend split evenly across orders driven, then within-order by line-item revenue"
                    : "Daily revenue share: ad/ad-set spend × this SKU's product revenue ÷ total product revenue for the same entity and day"
                }>
                  Ad Spend
                  <span className="ml-1 text-[10px] text-text-tertiary">
                    ({attributionMode === "equal" ? "eq" : "vw"})
                  </span>
                </th>
                <th className="px-3 py-3 text-right" title="Orders whose last-click UTM content maps to an ad and contain this SKU.">Orders</th>
                <th className="px-3 py-3 text-right" title="Order-level sales: the FULL value of those orders, counted once per order. Equals LC Revenue + Halo Rev exactly — this SKU's lines plus everything else in the same baskets.">Order Value</th>
                <th className="px-3 py-3 text-right" title="Total units in those orders, every SKU counted. The unit-count twin of Order Sales, and equal to LC Units + Halo Units.">Total Items</th>
                <th className="px-3 py-3 text-right" title="Average value of the FULL orders this SKU appeared in — Order Sales ÷ LC Orders.">Avg Order Value</th>
                <th className="px-3 py-3 text-right" title="Ad spend ÷ LC Orders. What one ORDER cost to win. Runs above Cost/Unit by the Qty/Order factor.">
                  Cost / Order
                  <span className="ml-1 text-[10px] text-text-tertiary">
                    ({attributionMode === "equal" ? "eq" : "vw"})
                  </span>
                </th>
                <th className="border-l border-border-soft px-3 py-3 text-right" title="Units of THIS SKU sold in those orders. An order holding 3 counts as 3.">Units Sold</th>
                <th className="px-3 py-3 text-right" title="Paid revenue: sales value of THIS SKU's units in orders that name a Meta ad. The rest of the basket is Halo Rev.">Paid Sales</th>
                <th className="px-3 py-3 text-right" title="Total revenue: sales value of THIS SKU's units in every order of the period, whatever brought it. Paid Sales is the part ad orders sold.">Total Sales</th>
                <th className="px-3 py-3 text-right" title="Average selling price net — LC Revenue ÷ LC Units.">Avg Price</th>
                <th className="px-3 py-3 text-right" title="Average units of THIS SKU per order. What separates Cost/Order from Cost/Unit.">Units / Order</th>
                <th className="px-3 py-3 text-right" title="Ad spend ÷ LC Units — what one UNIT cost to sell. Compare against ASP Net and Break-even CPIS.">
                  Cost / Unit
                  <span className="ml-1 text-[10px] text-text-tertiary">
                    ({attributionMode === "equal" ? "eq" : "vw"})
                  </span>
                </th>
                <th className="px-3 py-3 text-right" title="ACoS: allocated ad spend ÷ this SKU's sales, as a percentage. The inverse of LC ROAS. Profitable while under the break-even ACoS (unit profit ÷ price).">
                  Ad Cost %
                  <span className="ml-1 text-[10px] text-text-tertiary">
                    ({attributionMode === "equal" ? "eq" : "vw"})
                  </span>
                </th>
                <th className="px-3 py-3 text-right" title="LC Revenue ÷ allocated ad spend.">
                  Return on Spend
                  <span className="ml-1 text-[10px] text-text-tertiary">
                    ({attributionMode === "equal" ? "eq" : "vw"})
                  </span>
                </th>
                <th className="px-3 py-3 text-right" title="Break-even CPIS: what one unit earns after every cost EXCEPT advertising — the most ad spend a unit can carry before it loses money. A property of the product, so it does not change with the attribution mode.">
                  Break-even Cost
                </th>
                <th className="px-3 py-3 text-right" title="Headroom = Break-even CPIS − LC Cost/Unit. Profit left on each unit after paying for the ad that sold it. NEGATIVE means every unit sold loses money.">
                  Profit / Unit
                  <span className="ml-1 text-[10px] text-text-tertiary">
                    ({attributionMode === "equal" ? "eq" : "vw"})
                  </span>
                </th>
                {/* HALO group (2026-09-04) -- basket co-occurrence
                    over Meta-family traffic. For every SKU in a mixed
                    basket that came from utm_source in {meta, facebook,
                    ig, instagram, fb, igshopping}, halo_units +
                    halo_revenue count the OTHER SKUs bought alongside
                    it in the same order. Independent of ad_spend --
                    includes both paid ads and organic Meta traffic.
                    Symmetric across the basket. See refresh_cpis_utm.py. */}
                <th className="border-l border-border-soft px-3 py-3 text-right" title="Halo revenue: revenue from OTHER SKUs in the same Meta/IG-sourced basket, credited to this SKU. Basket {A ₹700 + B ₹300} gives A halo_revenue=₹300 and B halo_revenue=₹700. Includes paid + organic Meta traffic.">Other Sales</th>
                <th className="px-3 py-3 text-right" title="Halo units: unit count of OTHER SKUs in the same Meta/IG-sourced basket. Symmetric across the basket.">Other Units</th>
                <th className="px-3 py-3 text-right" title="Halo orders: number of Meta/IG-sourced orders that also contained at least one other master SKU alongside this one.">Mixed Orders</th>
                <th className="px-3 py-3 text-right" title="Halo Spend intentionally 0. Ad spend is already fully distributed across every SKU in the basket via ad_spend/ad_spend_vw -- charging halo_spend on top would double-count.">Other Spend</th>
                <th className="px-3 py-3 text-right"
                    title="Halo Sale % = halo_orders / (attributed_orders + halo_orders). High = this SKU rides along in baskets rather than being the reason for the sale.">
                  Rides Along %
                </th>
                <th className="px-3 py-3 text-right"
                    title="Pipeline available to test = untested video + untested graphic backlog. Rolled together since the merchant thinks of them as one pool.">
                  Pipeline<br/>Avail
                </th>
                {/* INVENTORY — all three columns from ONE Shopify source
                    (2026-09-04): products.variants[].inventoryQuantity.
                    Previously Units came off the ShopifyQL daily grain
                    and the two rates off MapleMonk/BigQuery, so they
                    never quite tied out; now they share a grain.
                    2026-09-03: dropped MM Stock, Sales 45d, Lead Time.
                    2026-10-13: a SKU on several listings now takes the
                    ACTIVE one's quantity. A duplicate listing has its
                    own inventory items and does not sell, so its figure
                    is frozen at creation — and it was winning the MAX
                    on 26 of 100 SKUs (SMCSS read 1,244 for a real 796). */}
                <th className="border-l border-border-soft px-3 py-3 text-right" title="Live Shopify inventory summed across every variant SKU of this master SKU, one quantity per SKU. Where a SKU sits on several listings (price tests, A/B duplicates) the ACTIVE listing's quantity is used — each listing carries its own inventory items, and an unpublished duplicate never sells, so its count is frozen at the day it was created. SKUs that exist only on a draft or archived listing keep that figure, as it is the only one there is. Excludes combo/set bundles, whose counts are bundle counts rather than this SKU's units. Oversold variants (negative quantity) count as 0.">Units in Stock</th>
                <th className="px-3 py-3 text-right" title="% of this SKU's variants holding stock right now — Shopify variants with inventoryQuantity > 0 / all variant SKUs, on the same one-quantity-per-SKU rule as Units in Stock (ACTIVE listing preferred).">Var In-Stock %</th>
                <th className="px-3 py-3 text-right" title="% of distinct sizes still available for this SKU in any color, from the _<size> suffix on the Shopify variant SKU. Catches size-run gaps that variant-level rate can hide.">Size In-Stock %</th>
                <th className={`px-3 py-3 text-right ${STALE_COL}`}
                    title="NOT REFRESHED AUTOMATICALLY — the MapleMonk pull that fed this was removed on 16 Oct 2026; the shaded figures need a manual update. In-Process Days of Cover: stock already on purchase orders (MapleMonk total_inprogress — Shopify has no equivalent) divided by the trailing 30-day average daily units sold from Shopify. How long the incoming pipeline lasts at the current rate.">
                  IP DOQ <span className="font-normal">· manual</span>
                </th>
                <th className="px-3 py-3 text-right"
                    title="Total Days on Hand = Units in Stock ÷ DoQ. Days of cover from what is on the shelf right now, at the trailing 30-day Shopify sales rate. Blank when the SKU sold nothing in 30 days (no rate to divide by).">
                  Total DOH
                </th>
                <th className="px-3 py-3 text-right"
                    title="Out-of-stock rate over the trailing 30 days: the share of variant-days that closed with no sellable stock. 50% means half of this SKU's variant-days were out of stock — e.g. half the sizes out all month, or every size out half the month.">
                  OOS %
                </th>
                <th className={`px-3 py-3 text-right ${STALE_COL}`}
                    title="NOT REFRESHED AUTOMATICALLY — the lead time comes from the MapleMonk pull removed on 16 Oct 2026; the shaded figures need a manual update. Tentative replenish date = today + lead_time. Naive projection assuming the PO fires now.">
                  Replenish <span className="font-normal">· manual</span>
                </th>
                {/* Sell-through planning. Both columns are Shopify-sourced now:
                    DoQ always was, and OOS 30d moved off MapleMonk/BigQuery on
                    2026-10-16 when that pull was dropped and the cell froze at
                    as_of_date 2026-10-01. */}
                <th className="border-l border-border-soft px-3 py-3 text-right" title="DoQ (Daily Order Quantity) — average units of this SKU sold per day over the trailing 30 days, from Shopify. This is the rate Total DOH divides by: DOH = Units in Stock ÷ DoQ.">DoQ</th>
                <th className="px-3 py-3 text-right" title="Worst-case OOS days in the last 30 days — the single variant of this SKU that spent the most days with no sellable stock, counted off Shopify's daily inventory grain. Depth, where OOS % is breadth: one size gone all month reads 30 here and barely moves OOS %.">OOS 30d</th>
                {/* 2026-09-03: per-size stock columns (XS -> 5XL) removed
                    from the main table. Var In-Stock % + Size In-Stock %
                    above cover the "how much of the range can I sell"
                    question; per-size drill-down should live in a modal
                    if needed later. */}
              </tr>
            </thead>
            <tbody>
              {displayedRows.map((row) => (
                <tr
                  key={row.master_sku}
                  onClick={() => setDrilldownSku({ master_sku: row.master_sku, product_name: row.product_name })}
                  className="cursor-pointer border-b border-border-soft hover:bg-bg-surface"
                  title={`Click to see every ad matched to ${row.master_sku}`}
                >
                  {/* PRODUCT group (sticky) -- must match the header's
                      w-[110px] so the sticky Product cell docks flush
                      against SKU Code with no gap for scrolled columns
                      to bleed through. */}
                  <td className="sticky left-0 z-10 w-[110px] min-w-[110px] bg-white px-4 py-2.5 font-mono text-[13px] font-medium text-text-primary">
                    {row.master_sku}
                  </td>
                  <td className="sticky left-[110px] z-10 bg-white px-3 py-2.5 text-[12px] text-text-primary max-w-[220px] truncate" title={row.product_name ?? undefined}>
                    {row.product_name ?? <span className="text-text-tertiary">—</span>}
                  </td>
                  <td className="px-3 py-2.5 text-[12px]">
                    {row.category ? (
                      <CategoryChip category={row.category} />
                    ) : (
                      <span className="text-text-tertiary">—</span>
                    )}
                  </td>
                  {/* Cost model cluster (ops-sheet fixed-% assumption).
                      The Price range cell that preceded this was removed
                      2026-09-04 -- Selling Price is the same ladder. */}
                  <td className="border-l border-border-soft px-3 py-2.5 text-right font-mono text-[12px] text-text-primary">
                    {row.selling_price !== null ? fmtINRFull(row.selling_price) : "—"}
                  </td>
                  <td className="px-3 py-2.5 text-right font-mono text-[12px] text-text-secondary">
                    {row.cogs !== null ? fmtINRFull(row.cogs) : "—"}
                  </td>
                  <td className="px-3 py-2.5 text-right font-mono text-[12px] text-text-primary">
                    {row.gross_margin_pct !== null ? `${row.gross_margin_pct.toFixed(0)}%` : "—"}
                  </td>
                  <td className="px-3 py-2.5 text-right font-mono text-[12px] text-text-primary">
                    {row.contribution_margin !== null ? fmtINRFull(row.contribution_margin) : "—"}
                  </td>
                  <td className="px-3 py-2.5 text-right font-mono text-[12px] text-text-secondary">
                    {row.logistics_return !== null ? fmtINRFull(row.logistics_return) : "—"}
                  </td>
                  <td className="px-3 py-2.5 text-right font-mono text-[12px] text-text-primary">
                    {row.variant_count ?? "—"}
                  </td>
                  <td className="px-3 py-2.5 text-right font-mono text-[12px] text-text-primary">
                    {row.available_variant_count !== null && row.variant_count !== null ? (
                      <span>
                        <span
                          className={
                            row.available_variant_count === 0
                              ? "text-error-text"
                              : row.available_variant_count < row.variant_count / 2
                                ? "text-warning-text"
                                : "text-success-text"
                          }
                        >
                          {row.available_variant_count}
                        </span>
                        <span className="text-text-tertiary">/{row.variant_count}</span>
                      </span>
                    ) : (
                      "—"
                    )}
                  </td>
                  {/* NAME-MATCHED group -- "Match Ads" swaps between
                      name-matched and utm-matched based on toggle. */}
                  <td className="border-l border-border-soft px-3 py-2.5 text-right font-mono text-[12px] text-text-secondary">
                    {matchCount(row) ?? "—"}
                  </td>
                  <td className="px-3 py-2.5 text-right font-mono text-[12px] text-text-primary">
                    {activeCount(row) ?? "—"}
                  </td>
                  <td className="px-3 py-2.5 text-right font-mono text-[12px]">
                    {winnerCount(row) != null ? (
                      <span
                        className={
                          (winnerCount(row) ?? 0) > 0
                            ? "text-success-text font-semibold"
                            : "text-text-tertiary"
                        }
                      >
                        {winnerCount(row)}
                      </span>
                    ) : (
                      "—"
                    )}
                  </td>
                  {content && CONTENT_COLS.map(([h, , k], i) => {
                    const v = content[row.master_sku]?.[k];
                    return (
                      <td key={h} className={`px-3 py-2.5 text-right font-mono text-[12px] ${i === 0 ? "border-l border-border-soft" : ""}`}>
                        {v ? <span className="text-text-primary">{v}</span> : <span className="text-text-tertiary">—</span>}
                      </td>
                    );
                  })}
                  {/* Untested-asset counts. Zero rendered as a muted dash
                      so backlog SKUs stand out visually. */}
                  {/* A count opens the untested assets themselves, not the row's ads. */}
                  {(["video", "graphic"] as const).map((media) => {
                    const n = media === "video" ? row.untested_video_ct : row.untested_graphic_ct;
                    return (
                      <td key={media} className={`px-3 py-2.5 text-right font-mono text-[12px] ${media === "video" ? "border-l border-border-soft" : ""}`}>
                        {n ? (
                          <button type="button" title={`See the ${n} untested ${media}${n === 1 ? "" : "s"} for ${row.master_sku}`}
                                  onClick={(e) => { e.stopPropagation(); setUntestedFor({ sku: row.master_sku, name: row.product_name, media }); }}
                                  className="underline decoration-dotted underline-offset-2 hover:decoration-solid">
                            <UntestedCell n={n} />
                          </button>
                        ) : <UntestedCell n={n} />}
                      </td>
                    );
                  })}
                  <td className="px-3 py-2.5 text-right font-mono text-[12px] text-text-tertiary"
                      title="An untested influencer post has no ad, so there is no SKU to read.">
                    —
                  </td>
                  <td className="border-l border-border-soft px-3 py-2.5 text-right font-mono text-[12px]">
                    <IdleCell n={row.tested_idle_video_ct} />
                  </td>
                  <td className="px-3 py-2.5 text-right font-mono text-[12px]">
                    <IdleCell n={row.tested_idle_graphic_ct} />
                  </td>
                  <td className="px-3 py-2.5 text-right font-mono text-[12px]">
                    <IdleCell n={row.tested_idle_influencer_ct} />
                  </td>
                  {!content && (
                    <td className="border-l border-border-soft px-3 py-2.5 text-right font-mono text-[12px]">
                      <RequiredCreativesCell
                        required={row.required_creatives_per_week}
                        weeklySpend={row.weekly_ad_spend}
                        backlog={(row.untested_video_ct ?? 0) + (row.untested_graphic_ct ?? 0)}
                      />
                    </td>
                  )}
                  <td className="px-3 py-2.5 text-right font-mono text-[12px] text-text-primary">
                    {fmtINRFull(row.active_spend_per_day)}
                  </td>
                  <td className="px-3 py-2.5 text-right">
                    <SpendTrendCell trend={currentTrends?.[row.master_sku]} loading={currentTrends === null} />
                  </td>
                  {spendMatchMode === "ad_name" && (
                    <td className="px-3 py-2.5 text-right font-mono text-[12px] text-text-primary">
                      {fmtINRFull(row.name_matched_spend)}
                    </td>
                  )}
                  <td className="px-3 py-2.5 text-right font-mono text-[12px] text-text-primary">
                    {fmtNumFull(spendMatchMode === "ad_name" ? row.name_matched_ncp : row.utm_matched_ncp)}
                  </td>
                  <td className="px-3 py-2.5 text-right">
                    <RoasChip roas={row.name_matched_roas_lifetime} />
                  </td>
                  {/* Return % from BQ. Red at 30%+, amber at 20-30%. */}
                  <td className={`px-3 py-2.5 text-right font-mono text-[12px] font-medium ${
                    row.return_rate_pct === null
                      ? "text-text-tertiary"
                      : row.return_rate_pct >= 30
                        ? "text-error-text"
                        : row.return_rate_pct >= 20
                          ? "text-warning-text"
                          : "text-text-primary"
                  }`}
                  title={row.refund_value !== null && row.return_units !== null
                    ? `${row.return_units} units, ₹${Math.round(row.refund_value).toLocaleString("en-IN")} refunded`
                    : undefined}>
                    {row.return_rate_pct !== null ? `${row.return_rate_pct.toFixed(1)}%` : "—"}
                  </td>
                  {/* Net ROAS: same chip styling as ROAS but with the
                      return-adjusted number. */}
                  <td className="px-3 py-2.5 text-right">
                    <RoasChip roas={row.net_roas} />
                  </td>
                  <td className="px-3 py-2.5 text-right">
                    <RoasChip roas={row.name_matched_nc_roas} />
                  </td>
                  {/* LAST-CLICK group -- order tier, then unit tier. */}
                  {(() => {
                    const spend = attributionMode === "equal" ? row.ad_spend : row.ad_spend_vw;
                    const cpo   = attributionMode === "equal" ? row.cost_per_order : row.cost_per_order_vw;
                    const cpu   = attributionMode === "equal" ? row.cost_per_unit_sold : row.cost_per_unit_sold_vw;
                    const acos  = attributionMode === "equal" ? row.acos : row.acos_vw;
                    const head  = attributionMode === "equal" ? row.headroom : row.headroom_vw;
                    // Break-even ACoS is unit profit / price. Past it the
                    // SKU is losing money -- the same fact headroom states
                    // in rupees, so the two colour together.
                    const beAcos =
                      row.break_even_cpis !== null && row.avg_selling_price
                        ? (row.break_even_cpis / row.avg_selling_price) * 100
                        : null;
                    const num = "px-3 py-2.5 text-right font-mono text-[12px] text-text-primary";
                    return (
                      <>
                        {/* ── order level ── */}
                        <td className={`border-l border-border-soft ${num}`}>{fmtINRFull(spend)}</td>
                        <td className={num}>{fmtNumFull(row.attributed_orders)}</td>
                        <td className={num}>{fmtINRFull(row.order_revenue)}</td>
                        <td className={num}>{fmtNumFull(row.order_units)}</td>
                        <td className={num}>{fmtINRFull(row.lc_avg_order_value)}</td>
                        <td className={num}>{fmtINRFull(cpo)}</td>
                        {/* ── unit level ── */}
                        <td className={`border-l border-border-soft ${num}`}>{fmtNumFull(row.attributed_units)}</td>
                        <td className={num}>{fmtINRFull(row.attributed_revenue)}</td>
                        <td className={num}>{row.total_revenue == null ? "—" : fmtINRFull(row.total_revenue)}</td>
                        <td className={num}>{fmtINRFull(row.avg_selling_price)}</td>
                        <td className={num}>
                          {row.lc_avg_qty_per_order !== null ? row.lc_avg_qty_per_order.toFixed(2) : "—"}
                        </td>
                        <td className={num}>{fmtINRFull(cpu)}</td>
                        <td className={`px-3 py-2.5 text-right font-mono text-[12px] font-medium ${
                          acos === null
                            ? "text-text-tertiary"
                            : beAcos !== null && acos > beAcos
                              ? "text-error-text"
                              : "text-text-primary"
                        }`}
                        title={beAcos !== null ? `Break-even ACoS ${beAcos.toFixed(1)}%` : undefined}>
                          {acos !== null ? `${acos.toFixed(1)}%` : "—"}
                        </td>
                        <td className="px-3 py-2.5 text-right">
                          <RoasChip roas={attributionMode === "equal" ? row.roas : row.roas_vw} />
                        </td>
                        <td className={num}>
                          {row.break_even_cpis !== null ? fmtINRFull(row.break_even_cpis) : "—"}
                        </td>
                        <td className={`px-3 py-2.5 text-right font-mono text-[12px] font-medium ${
                          head === null
                            ? "text-text-tertiary"
                            : head < 0
                              ? "text-error-text"
                              : "text-text-primary"
                        }`}>
                          {head !== null ? fmtINRFull(head) : "—"}
                        </td>
                      </>
                    );
                  })()}
                  {/* HALO group */}
                  <td className="border-l border-border-soft px-3 py-2.5 text-right font-mono text-[12px] text-text-secondary">
                    {fmtINRFull(row.halo_revenue)}
                  </td>
                  <td className="px-3 py-2.5 text-right font-mono text-[12px] text-text-secondary">
                    {fmtNumFull(row.halo_units)}
                  </td>
                  <td className="px-3 py-2.5 text-right font-mono text-[12px] text-text-secondary">
                    {fmtNumFull(row.halo_orders)}
                  </td>
                  <td className="px-3 py-2.5 text-right font-mono text-[12px] text-text-secondary">
                    {fmtINRFull(row.halo_spend)}
                  </td>
                  {/* Halo Sale % + Pipeline. Halo % is red-highlighted when
                      the SKU rides too heavily on baskets (>50%) rather
                      than driving its own sales. */}
                  <td className={`px-3 py-2.5 text-right font-mono text-[12px] font-medium ${
                    row.halo_sale_pct === null
                      ? "text-text-tertiary"
                      : row.halo_sale_pct >= 50
                        ? "text-warning-text"
                        : "text-text-primary"
                  }`}>
                    {row.halo_sale_pct !== null ? `${row.halo_sale_pct.toFixed(0)}%` : "—"}
                  </td>
                  <td className={`px-3 py-2.5 text-right font-mono text-[12px] font-medium ${
                    (row.pipeline_avail_to_test ?? 0) >= 5
                      ? "text-success-text"
                      : (row.pipeline_avail_to_test ?? 0) > 0
                        ? "text-text-primary"
                        : "text-text-tertiary"
                  }`}>
                    {row.pipeline_avail_to_test ?? "—"}
                  </td>
                  {/* INVENTORY: Units in Stock + in-stock-rate breadth,
                      all from Shopify variant inventoryQuantity.
                      MM Stock / Sales 45d / Lead Time removed 2026-09-03. */}
                  <td className="border-l border-border-soft px-3 py-2.5 text-right font-mono text-[12px] text-text-primary">
                    {fmtNumFull(row.units_in_stock)}
                  </td>
                  {/* Variant in-stock rate: red < 50%, amber 50-79%, green >= 80% */}
                  <td
                    className={`px-3 py-2.5 text-right font-mono text-[12px] font-medium ${
                      row.variant_in_stock_rate === null
                        ? "text-text-tertiary"
                        : row.variant_in_stock_rate >= 80
                          ? "text-success-text"
                          : row.variant_in_stock_rate >= 50
                            ? "text-warning-text"
                            : "text-error-text"
                    }`}
                    title={
                      row.variant_in_stock_ct !== null && row.variant_total_ct !== null
                        ? `${row.variant_in_stock_ct} of ${row.variant_total_ct} Shopify variants in stock`
                        : undefined
                    }
                  >
                    {row.variant_in_stock_rate !== null ? `${row.variant_in_stock_rate.toFixed(0)}%` : "—"}
                  </td>
                  <td
                    className={`px-3 py-2.5 text-right font-mono text-[12px] font-medium ${
                      row.size_in_stock_rate === null
                        ? "text-text-tertiary"
                        : row.size_in_stock_rate >= 80
                          ? "text-success-text"
                          : row.size_in_stock_rate >= 50
                            ? "text-warning-text"
                            : "text-error-text"
                    }`}
                    title={
                      row.size_in_stock_ct !== null && row.size_total_ct !== null
                        ? `${row.size_in_stock_ct} of ${row.size_total_ct} distinct sizes still available`
                        : undefined
                    }
                  >
                    {row.size_in_stock_rate !== null ? `${row.size_in_stock_rate.toFixed(0)}%` : "—"}
                  </td>
                  {/* IP DOQ / Total DOH / OOS % / Tentative Replenish */}
                  <td className={`px-3 py-2.5 text-right font-mono text-[12px] text-text-primary ${STALE_COL}`}
                      title={row.mm_as_of_date ? `Source last updated ${row.mm_as_of_date}` : undefined}>
                    {row.ip_doq !== null ? `${row.ip_doq.toFixed(0)}d` : "—"}
                  </td>
                  <td className="px-3 py-2.5 text-right font-mono text-[12px] text-text-primary">
                    <DaysOfCoverCell value={row.total_doh} />
                  </td>
                  <td className={`px-3 py-2.5 text-right font-mono text-[12px] font-medium ${
                    row.oos_pct === null
                      ? "text-text-tertiary"
                      : row.oos_pct >= 50
                        ? "text-error-text"
                        : row.oos_pct >= 20
                          ? "text-warning-text"
                          : "text-success-text"
                  }`}>
                    {row.oos_pct !== null ? `${row.oos_pct.toFixed(0)}%` : "—"}
                  </td>
                  <td className={`px-3 py-2.5 text-right font-mono text-[12px] text-text-secondary ${STALE_COL}`}
                      title={row.mm_as_of_date ? `Lead time last updated ${row.mm_as_of_date}` : undefined}>
                    {row.tentative_replenish_date ?? "—"}
                  </td>
                  {/* Sell-through planning (DoQ + OOS, both from Shopify) */}
                  <td className="border-l border-border-soft px-3 py-2.5 text-right font-mono text-[12px] text-text-primary">
                    {row.daily_order_qty !== null ? row.daily_order_qty.toFixed(1) : "—"}
                  </td>
                  <td className="px-3 py-2.5 text-right font-mono text-[12px]">
                    <OosCell value={row.oos_days_30} outOf={30} />
                  </td>
                </tr>
              ))}
              {rows.length === 0 && (
                <tr>
                  <td colSpan={49 + (content ? CONTENT_COLS.length - 1 : 0)} className="px-4 py-6 text-center text-text-secondary">
                    No SKUs match these filters.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
          {rows.length > 0 && (
            <div className="flex flex-wrap items-center gap-3 border-t border-border-soft px-3 py-2 text-xs text-text-secondary">
              <span>
                Showing {visiblePage * DISPLAY_PAGE_SIZE + 1}–{Math.min((visiblePage + 1) * DISPLAY_PAGE_SIZE, rows.length)} of {rows.length} loaded SKUs
              </span>
              <span className="ml-auto flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setPage(Math.max(0, visiblePage - 1))}
                  disabled={visiblePage === 0 || loading || showingPreviousResults}
                  className="rounded border border-border-primary px-2 py-1 hover:bg-bg-muted disabled:opacity-40"
                >
                  Previous
                </button>
                <span>Page {visiblePage + 1} of {pageCount}</span>
                <button
                  type="button"
                  onClick={() => setPage(Math.min(pageCount - 1, visiblePage + 1))}
                  disabled={visiblePage >= pageCount - 1 || loading || showingPreviousResults}
                  className="rounded border border-border-primary px-2 py-1 hover:bg-bg-muted disabled:opacity-40"
                >
                  Next
                </button>
              </span>
            </div>
          )}
          {rows.length < total && (
            <div className="border-t border-border-soft p-3 text-center">
              <button
                onClick={loadMore}
                disabled={loadingMore || loading || showingPreviousResults}
                className="rounded-md bg-bg-muted px-4 py-1.5 text-xs font-medium text-text-primary transition-colors hover:bg-bg-muted disabled:opacity-40"
              >
                {loadingMore ? "Loading…" : `Load more (${rows.length} of ${total})`}
              </button>
            </div>
          )}
        </div>
      ) : null}
      </CollapsibleSection>
      {drilldownSku && (
        <MatchedAdsModal
          masterSku={drilldownSku.master_sku}
          productName={drilldownSku.product_name}
          onClose={() => setDrilldownSku(null)}
        />
      )}
      {untestedFor && <UntestedAssetsModal {...untestedFor} onClose={() => setUntestedFor(null)} />}
    </>
  );
}

/** Accordion-style section header with a chevron toggle. Used to fold
 *  the KPI strip / main table so the CPIS page stops
 *  eating scroll when the merchant isn't looking at one of them. */
function CollapsibleSection({
  title,
  subtitle,
  open,
  onToggle,
  children,
}: {
  title: string;
  subtitle?: string;
  open: boolean;
  onToggle: () => void;
  children: React.ReactNode;
}) {
  /* Rules, never boxes. This was a rounded card carrying both a border
     and a shadow, which the surface brief rules out, and nesting the
     table inside it put a second frame around something already framed
     by the page. The fold survives -- it is useful -- as a rule with the
     title sitting on it and a drawn chevron, not a typed one. */
  return (
    <div className="flex flex-col">
      <button
        onClick={onToggle}
        className="group flex w-full items-center justify-between gap-3 border-b border-border-primary py-2 text-left"
        aria-expanded={open}
      >
        <div className="flex items-baseline gap-3">
          <span className="text-[13px] font-semibold text-text-primary">{title}</span>
          {subtitle && <span className="text-[11.5px] text-text-tertiary">{subtitle}</span>}
        </div>
        <span className={`text-text-tertiary transition-transform group-hover:text-text-primary ${open ? "" : "-rotate-90"}`}>
          <MarkChevron />
        </span>
      </button>
      {open && <div className="pt-3">{children}</div>}
    </div>
  );
}

/** Modal that opens when a CPIS row is clicked. Fetches every ad whose
 *  ad_name contains the master SKU (word-boundary match) and shows them
 *  in a compact scrollable table with status + category + Meta metrics.
 *  ACTIVE ads sort first (via the endpoint's ORDER BY), so the merchant
 *  sees what's currently spending immediately. */
/** The assets behind an Untested Video / Graphic count: made, with a file, never run in an ad. */
function UntestedAssetsModal({ sku, name, media, onClose }: { sku: string; name: string | null; media: "video" | "graphic"; onClose: () => void }) {
  const [rows, setRows] = useState<CpisUntestedAsset[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    fetchCpisUntestedAssets(sku, media).then((r) => live && setRows(r))
      .catch((e: unknown) => live && setError(e instanceof ApiError ? e.message : "Could not load the untested assets."));
    return () => { live = false; };
  }, [sku, media]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-text-primary/50 p-4" onClick={onClose}
         role="dialog" aria-modal="true" aria-label={`Untested ${media}s for ${sku}`}>
      <div className="flex max-h-[90vh] w-full max-w-4xl flex-col overflow-hidden rounded-xl border border-border-primary bg-white shadow-2xl" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-start justify-between border-b border-border-primary px-5 py-4">
          <div className="min-w-0">
            <div className="text-[11px] uppercase tracking-wider text-text-tertiary">Untested {media}s for</div>
            <div className="mt-1 flex items-baseline gap-3">
              <span className="font-mono text-[20px] font-bold text-text-primary">{sku}</span>
              {name && <span className="truncate text-sm text-text-secondary">{name}</span>}
            </div>
            <div className="mt-1 text-[11px] text-text-tertiary">
              {media === "video" ? "Videos" : "Graphics"} that have a file and have never run in a Meta ad. Newest first.
            </div>
          </div>
          <button onClick={onClose} aria-label="Close" className="rounded-full p-1.5 text-text-secondary hover:bg-bg-surface hover:text-text-primary">✕</button>
        </div>
        <div className="flex-1 overflow-auto">
          {error && <div className="m-4 rounded-md border border-error-mid bg-error-bg p-3 text-sm text-error-text">{error}</div>}
          {!error && rows === null && <p className="p-6 text-center text-sm text-text-secondary">Loading untested {media}s…</p>}
          {rows && rows.length === 0 && <p className="p-6 text-center text-sm text-text-secondary">No untested {media}s for this product.</p>}
          {rows && rows.length > 0 && (
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="whitespace-nowrap border-b border-border-primary bg-bg-base text-[10px] font-semibold uppercase tracking-wider text-text-secondary">
                  <th className="sticky top-0 bg-bg-base px-4 py-3">Asset ID</th>
                  <th className="sticky top-0 bg-bg-base px-3 py-3">Name</th>
                  <th className="sticky top-0 bg-bg-base px-3 py-3">Type</th>
                  <th className="sticky top-0 bg-bg-base px-3 py-3">Made on</th>
                  <th className="sticky top-0 bg-bg-base px-3 py-3">File</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((a) => (
                  <tr key={a.id} className="border-b border-border-soft">
                    <td className="whitespace-nowrap px-4 py-2.5 font-mono text-[12px] font-medium text-text-primary">{a.id}</td>
                    <td className="max-w-[360px] break-all px-3 py-2.5 text-[12px] text-text-primary">{a.nomenclature ?? "—"}</td>
                    <td className="whitespace-nowrap px-3 py-2.5 text-[12px] text-text-secondary">{[a.kind, a.sub_kind].filter(Boolean).join(" · ") || "—"}</td>
                    <td className="whitespace-nowrap px-3 py-2.5 font-mono text-[12px] text-text-secondary">{a.produced ?? "—"}</td>
                    <td className="whitespace-nowrap px-3 py-2.5 text-[12px]">
                      {a.link && /^https?:\/\//.test(a.link)
                        ? <a href={a.link} target="_blank" rel="noreferrer" className="underline underline-offset-2">Open</a>
                        : <span className="text-text-tertiary">—</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>
  );
}

function MatchedAdsModal({
  masterSku,
  productName,
  onClose,
}: {
  masterSku: string;
  productName: string | null;
  onClose: () => void;
}) {
  const [ads, setAds] = useState<CpisMatchedAdRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [statusFilter, setStatusFilter] = useState<"all" | "active" | "paused">("all");
  // The same product two ways: its ads one by one, or grouped by the page they land on.
  const [view, setView] = useState<"ads" | "landing">("ads");

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    fetchCpisMatchedAds(masterSku)
      .then((res) => !cancelled && setAds(res.ads))
      .catch((err: unknown) =>
        !cancelled && setError(err instanceof ApiError ? err.message : "Could not load matched ads."),
      )
      .finally(() => !cancelled && setLoading(false));
    return () => {
      cancelled = true;
    };
  }, [masterSku]);

  // ESC-to-close for keyboard users.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const filtered = ads.filter((a) => {
    if (statusFilter === "all") return true;
    if (statusFilter === "active") return a.ad_effective_status === "ACTIVE";
    return a.ad_effective_status !== "ACTIVE";
  });

  const totals = filtered.reduce(
    (acc, a) => {
      acc.spend += a.spend ?? 0;
      acc.ncp += a.ncp_count ?? 0;
      acc.conv += a.conv_value ?? 0;
      acc.impr += a.impressions ?? 0;
      acc.clicks += a.clicks ?? 0;
      return acc;
    },
    { spend: 0, ncp: 0, conv: 0, impr: 0, clicks: 0 },
  );
  const blendedRoas = totals.spend > 0 ? totals.conv / totals.spend : null;

  const activeCount = ads.filter((a) => a.ad_effective_status === "ACTIVE").length;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-text-primary/50 p-4"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-label={`Ads matched to ${masterSku}`}
    >
      <div
        className="flex max-h-[90vh] w-full max-w-6xl flex-col overflow-hidden rounded-xl border border-border-primary bg-white shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Modal header */}
        <div className="flex items-start justify-between border-b border-border-primary px-5 py-4">
          <div className="min-w-0">
            <div className="text-[11px] uppercase tracking-wider text-text-tertiary">Ads matched to</div>
            <div className="mt-1 flex items-baseline gap-3">
              <span className="font-mono text-[20px] font-bold text-text-primary">{masterSku}</span>
              {productName && <span className="truncate text-sm text-text-secondary">{productName}</span>}
            </div>
            <div className="mt-1 text-[11px] text-text-tertiary">
              Every ad whose name contains &quot;{masterSku}&quot; as a whole word (case-insensitive). Sourced
              from <code className="font-mono">ad_lifecycle</code>. Active ads listed first.
            </div>
          </div>
          <button
            onClick={onClose}
            className="rounded-full p-1.5 text-text-secondary hover:bg-bg-surface hover:text-text-primary"
            aria-label="Close"
          >
            ✕
          </button>
        </div>

        {/* Filter toolbar */}
        <div className="flex flex-wrap items-center gap-2 border-b border-border-primary bg-bg-base px-5 py-3">
          <Segmented options={[{ value: "ads", label: "Ads" }, { value: "landing", label: "Landing pages" }]}
                     value={view} onChange={(v) => setView(v as "ads" | "landing")} />
          {view === "ads" && (
            <>
              <span className="h-4 w-px bg-border-primary" aria-hidden />
              <Segmented
                options={[{ value: "all", label: `All (${ads.length})` }, { value: "active", label: `Active (${activeCount})` },
                          { value: "paused", label: `Paused (${ads.length - activeCount})` }]}
                value={statusFilter} onChange={(v) => setStatusFilter(v as "all" | "active" | "paused")} />
            </>
          )}
          {view === "ads" && !loading && filtered.length > 0 && (
            <div className="ml-auto flex items-center gap-4 text-[11px] text-text-secondary">
              <span>
                Total spend: <span className="font-mono font-semibold text-text-primary">{fmtINRFull(totals.spend)}</span>
              </span>
              <span>
                Total NCP: <span className="font-mono font-semibold text-text-primary">{fmtNumFull(totals.ncp)}</span>
              </span>
              <span>
                Blended ROAS: <RoasChip roas={blendedRoas} />
              </span>
            </div>
          )}
        </div>

        {view === "landing" && <CpisLandingPages masterSku={masterSku} />}
        {/* Ads table */}
        <div className={view === "ads" ? "flex-1 overflow-auto" : "hidden"}>
          {error && (
            <div className="m-4 rounded-md border border-error-mid bg-error-bg p-3 text-sm text-error-text">{error}</div>
          )}
          {loading ? (
            <p className="p-6 text-center text-sm text-text-secondary">Loading matched ads…</p>
          ) : filtered.length === 0 ? (
            <p className="p-6 text-center text-sm text-text-secondary">No ads match this filter.</p>
          ) : (
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="whitespace-nowrap border-b border-border-primary bg-bg-base text-[10px] font-semibold uppercase tracking-wider text-text-tertiary">
                  <th className="sticky top-0 bg-bg-base px-4 py-3">Ad Name</th>
                  <th className="sticky top-0 bg-bg-base px-3 py-3">Status</th>
                  <th className="sticky top-0 bg-bg-base px-3 py-3">Category</th>
                  <th className="sticky top-0 bg-bg-base px-3 py-3">Account</th>
                  <th className="sticky top-0 bg-bg-base px-3 py-3 text-right">Spend</th>
                  <th className="sticky top-0 bg-bg-base px-3 py-3 text-right">Impr</th>
                  <th className="sticky top-0 bg-bg-base px-3 py-3 text-right">CTR</th>
                  <th className="sticky top-0 bg-bg-base px-3 py-3 text-right">NCP</th>
                  <th className="sticky top-0 bg-bg-base px-3 py-3 text-right">Cost/NCP</th>
                  <th className="sticky top-0 bg-bg-base px-3 py-3 text-right">ROAS</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((ad) => (
                  <tr key={ad.ad_id} className="border-b border-border-soft hover:bg-bg-surface">
                    <td className="max-w-[340px] px-4 py-2 text-[12px] text-text-primary">
                      <div className="truncate" title={ad.ad_name ?? undefined}>
                        {ad.ad_name ?? <span className="text-text-tertiary">(unnamed)</span>}
                      </div>
                      <div className="mt-0.5 font-mono text-[10px] text-text-tertiary">{ad.ad_id}</div>
                    </td>
                    <td className="px-3 py-2">
                      <StatusPill status={ad.ad_effective_status} />
                    </td>
                    <td className="px-3 py-2">
                      {ad.category ? <CategoryFlagPill category={ad.category} /> : <span className="text-text-tertiary">—</span>}
                    </td>
                    <td className="max-w-[160px] truncate px-3 py-2 text-[11px] text-text-secondary" title={ad.account_name ?? undefined}>
                      {ad.account_name ?? "—"}
                    </td>
                    <td className="px-3 py-2 text-right font-mono text-[12px] text-text-primary">
                      {fmtINRFull(ad.spend)}
                    </td>
                    <td className="px-3 py-2 text-right font-mono text-[12px] text-text-secondary">
                      {fmtNumFull(ad.impressions)}
                    </td>
                    <td className="px-3 py-2 text-right font-mono text-[12px] text-text-secondary">
                      {ad.ctr !== null ? `${ad.ctr.toFixed(2)}%` : "—"}
                    </td>
                    <td className="px-3 py-2 text-right font-mono text-[12px] text-text-primary">
                      {fmtNumFull(ad.ncp_count)}
                    </td>
                    <td className="px-3 py-2 text-right font-mono text-[12px] text-text-primary">
                      {fmtINRFull(ad.cost_per_ncp)}
                    </td>
                    <td className="px-3 py-2 text-right">
                      <RoasChip roas={ad.roas} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>
  );
}

/** ACTIVE / PAUSED / IN_PROCESS pill, matches Meta's Ads Manager
 *  convention (green = ACTIVE, gray = otherwise). */
function StatusPill({ status }: { status: string | null }) {
  if (!status) return <span className="text-text-tertiary">—</span>;
  const isActive = status === "ACTIVE";
  const cls = isActive ? "bg-success-bg text-success-text" : "bg-bg-muted text-text-secondary";
  return (
    <span className={`inline-flex items-center rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wider ${cls}`}>
      {status}
    </span>
  );
}

/** Category pill (Winner / Incremental Winner / P0 / P1 / P2 / Result
 *  Awaited / Discarded) using CTD's existing .cat-* CSS classes. */
function CategoryFlagPill({ category }: { category: string }) {
  const key = category
    .toLowerCase()
    .replace(/incremental winner/, "iw")
    .replace(/winner/, "winner")
    .replace(/p0.*/, "priority")
    .replace(/p1.*/, "a1")
    .replace(/p2.*/, "a2")
    .replace(/result awaited/, "ra")
    .replace(/discarded/, "disc")
    .trim();
  return <span className={`cat-badge cat-${key}`}>{category}</span>;
}

/** Aggregate KPI strip for the name-matched CPIS view. Sums are over
 *  whatever rows are currently loaded (respecting only_matched + search).
 *  All numbers come from the name-matched columns (ads whose ad_name
 *  contains the master SKU) and the product/inventory context, since UTM
 *  attribution is deferred to the per-color-variant view. */
/** Ads with no product from their asset, name or a manual tag: the list
 *  to tag by hand. Loaded when opened, not with the page. */
function UntaggedAds({ window, fromDate, toDate }: {
  window: CpisUtmWindow; fromDate: string | null | undefined; toDate: string | null | undefined;
}) {
  const [ads, setAds] = useState<CpisUntaggedAd[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = () => {
    if (ads !== null) return;
    fetchCpisUntaggedAds(fromDate && toDate ? { from_date: fromDate, to_date: toDate } : { window })
      .then((res) => setAds(res.ads))
      .catch(() => setError("Could not load the list."));
  };
  return (
    <details className="mt-4 border-y border-border-primary" onToggle={(e) => e.currentTarget.open && load()}>
      <summary className="cursor-pointer py-2 text-[13px] font-semibold text-text-primary">
        Ads to tag by hand{ads ? ` (${ads.length})` : ""}
      </summary>
      <div className="px-4 pb-4">
        {error && <p className="text-sm text-text-secondary">{error}</p>}
        {!error && ads === null && <p className="text-sm text-text-secondary">Loading…</p>}
        {ads && ads.length === 0 && <p className="text-sm text-text-secondary">Every spending ad has a product.</p>}
        {ads && ads.length > 0 && (
          <>
            <div className="mb-2 flex justify-end">
              <ExportButton rows={ads} filename="cpis_ads_to_tag" />
            </div>
            <div className="max-h-96 overflow-auto">
              <table className="w-full text-left text-sm">
                <thead className="sticky top-0 bg-surface text-xs uppercase text-text-secondary">
                  <tr>
                    <th className="px-3 py-2">Ad name</th>
                    <th className="px-3 py-2">Why it has no product</th>
                    <th className="px-3 py-2">Landing page</th>
                    <th className="px-3 py-2 text-right">Spend</th>
                  </tr>
                </thead>
                <tbody>
                  {ads.map((ad) => (
                    <tr key={ad.ad_id} className="border-t border-border-soft">
                      <td className="px-3 py-2" title={ad.ad_id}>{ad.ad_name ?? ad.ad_id}</td>
                      <td className="px-3 py-2 text-text-secondary">{ad.reason ?? "—"}</td>
                      <td className="px-3 py-2 text-text-secondary">
                        {ad.landing_page_url ? ad.landing_page_url.replace(/^https?:\/\/[^/]+/, "").split("?")[0] || "/" : "—"}
                      </td>
                      <td className="px-3 py-2 text-right tabular-nums">{fmtINRFull(ad.spend)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </div>
    </details>
  );
}

type CpisPlacement = {
  direct: number; shared: number; fallback: number;
  metaOrders: number; identified: number; unidentifiedRevenue: number;
  paidRevenue: number | null; totalRevenue: number | null;
  routes: { route: string; ads: number; spend: number }[];
};

/** Tile rail colour by what the figure is about, so related tiles read as a group. */
const KPI_TONE: Record<string, string> = {
  "Attributed orders": CATEGORICAL_PALETTE[0], "Name matches": CATEGORICAL_PALETTE[0], "Meta orders": CATEGORICAL_PALETTE[0],
  "Total ad spend": CATEGORICAL_PALETTE[1], "Named-ad spend": CATEGORICAL_PALETTE[1], "Needs a product tag": CATEGORICAL_PALETTE[1],
  "Paid revenue": CATEGORICAL_PALETTE[2], "Total revenue": CATEGORICAL_PALETTE[2],
  "NCP": CATEGORICAL_PALETTE[3], "Cost / NCP (blended)": CATEGORICAL_PALETTE[3],
  // Cyan, not the palette red: red on a stock tile would read as a warning.
  "Units in stock": CATEGORICAL_PALETTE[5], "Avg DoQ": CATEGORICAL_PALETTE[5],
};

function CpisKpiStrip({
  rows,
  attributedOrders,
  windowLabel,
  spendMatchMode,
  metaTotalSpend,
  attributedSpend,
  untetheredSpend,
  untetheredParts,
  placement,
  dayMatched,
}: {
  rows: CpisUtmRow[];
  attributedOrders: number | null;
  windowLabel: string;
  /** A custom date range matches spend to orders DAY BY DAY; the preset
   *  windows match across the whole window. Same 30 days picked the two
   *  ways can differ by a fifth -- measured 2026-09-26: 93% attributed
   *  on the 30d preset against 72% on the same dates from the calendar,
   *  the gap being spend that converted on a later day than it spent.
   *  Neither is wrong, so the tile says which one it is doing. */
  dayMatched: boolean;
  spendMatchMode: "ad_name" | "utm_id";
  metaTotalSpend: number | null;
  attributedSpend: number | null;
  untetheredSpend: number | null;
  untetheredParts: { adUnknown: number | null; lag: number | null; noConversion: number | null };
  placement: CpisPlacement | null;
}) {
  // KPI tiles follow the same toggle the table uses so they always
  // reconcile with what's rendered below:
  //   ad_name mode   -> name_matched_* fields (strict, regex on ad_name).
  //                     Spend sums the paginated rows -- there's no
  //                     window-total analog for name-matched.
  //   utm_id mode    -> Ad spend tile uses meta_total_spend (window
  //                     total from silver, matches Ads Manager) with
  //                     an attribution-rate hint. This is what the
  //                     merchant asked for: the tile should show the
  //                     TRUE Meta total, not just the attributed slice.
  const isFractional = spendMatchMode === "utm_id";

  // Server-side DISTINCT count when we have one. Summing the per-SKU
  // column counts a two-SKU basket twice -- 22k against 19.3k real
  // orders over 30 days, a 14.7% overstatement on a tile labelled
  // "orders driven". The per-SKU column stays as it is; it means
  // "orders containing this SKU" and is right at that grain.
  const totalCount = isFractional
    ? attributedOrders ?? rows.reduce((s, r) => s + (r.attributed_orders ?? 0), 0)
    : rows.reduce((s, r) => s + (r.name_matched_ads ?? 0), 0);
  const totalNcp = isFractional
    ? rows.reduce((s, r) => s + (r.utm_matched_ncp ?? 0), 0)
    : rows.reduce((s, r) => s + (r.name_matched_ncp ?? 0), 0);

  // Ad-spend tile: TOTAL on the headline, attributed underneath.
  //
  // The headline is the number a first-time reader already has a model
  // for -- what Meta charged, the figure that matches Ads Manager. The
  // allocated slice is the one that needs explaining, so it sits below
  // rather than leading. An earlier cut led with the slice, because it
  // is what the Spend column beneath sums to; that made the tile and
  // the column agree and left the headline needing a paragraph before
  // it meant anything.
  //
  // The two are still both on the card and still labelled, so nothing
  // was hidden to achieve it -- what changed is which one a reader
  // meets first.
  //
  // In ad_name mode there is no window-total analog, so the headline
  // remains a sum over the LOADED rows and says so.
  const totalSpend = isFractional
    ? (metaTotalSpend ?? 0)
    : rows.reduce((s, r) => s + (r.name_matched_spend ?? 0), 0);

  const attrRate =
    isFractional && metaTotalSpend && metaTotalSpend > 0 && attributedSpend !== null
      ? (attributedSpend / metaTotalSpend) * 100
      : null;

  const totalStock = rows.reduce((s, r) => s + (r.units_in_stock ?? 0), 0);
  const totalVariants = rows.reduce((s, r) => s + (r.variant_count ?? 0), 0);
  // Average DoQ per product: the mean of the DoQ column over the products
  // that have one, so it reads against any single row of the table.
  const doqs = rows.map((r) => r.daily_order_qty).filter((v): v is number => v !== null);
  const totalDoq = doqs.reduce((s, v) => s + v, 0);
  const totalAvailable = rows.reduce((s, r) => s + (r.available_variant_count ?? 0), 0);
  // Every row carries the same snapshot stamp (it comes from a CROSS
  // JOIN), so the first non-null is the value for the whole table.
  // Rendered as a plain local date -- the hour is noise at a daily
  // ingest cadence.
  const inventoryAsOf = (() => {
    const raw = rows.find((r) => r.inventory_as_of)?.inventory_as_of;
    if (!raw) return null;
    const d = new Date(raw);
    return Number.isNaN(d.getTime())
      ? null
      : d.toLocaleDateString(undefined, { day: "2-digit", month: "short" });
  })();
  // Both sides from the attributed set. Dividing the Meta TOTAL by the
  // attributed NCP count would mix two populations and understate the
  // cost of an NCP by whatever share of spend never tied to an order.
  const costBasis = isFractional ? (attributedSpend ?? 0) : totalSpend;
  const blendedCostPerNcp = totalNcp > 0 && costBasis > 0 ? costBasis / totalNcp : null;

  // "60% attributed" reads as "40% of the budget did nothing" unless the
  // tile says otherwise, so spell out the three reasons the API measured.
  // They sum to the untethered figure exactly, on both the pre-computed
  // windows and a custom range.
  // Short on purpose. This ran to twelve lines: how the split works,
  // why it cannot reach the full total, a bullet for every bucket
  // including the zero ones, and a closing note about organic traffic.
  // All of it true, none of it answerable at a glance -- and the reader
  // is looking at a tile, not a document. What they need is the total,
  // how much of it landed on an order, and where the rest went. Buckets
  // holding nothing are left out entirely rather than printed as
  // "Rs 0 (0%)", which was most of the length.
  const untetheredInfo = (() => {
    if (!isFractional || untetheredSpend === null || metaTotalSpend === null) return undefined;
    // Spend follows the ad's landing page: say which route it took.
    if (placement && placement.direct + placement.fallback > 0) {
      const share = (n: number) =>
        metaTotalSpend > 0 ? `${((n / metaTotalSpend) * 100).toFixed(1)}%` : "";
      const out = [
        `Of ${fmtINRCompact(metaTotalSpend)} spent:`,
        `• ${fmtINRCompact(placement.direct)} (${share(placement.direct)}) — the ad's page is one product, so it takes the whole spend`,
        `• ${fmtINRCompact(placement.shared)} (${share(placement.shared)}) — a mixed page, shared by the orders its ads brought`,
        `• ${fmtINRCompact(placement.fallback)} (${share(placement.fallback)}) — no link or no order, shared by all Meta ad orders`,
      ];
      if (untetheredSpend >= 1) out.push(`• ${fmtINRCompact(untetheredSpend)} — not placed`);
      return out.join("\n");
    }
    const { adUnknown, lag, noConversion } = untetheredParts;
    if (adUnknown === null || lag === null || noConversion === null) {
      return `${fmtINRCompact(attributedSpend ?? 0)} allocated by same-day product revenue. `
        + `${fmtINRCompact(untetheredSpend)} remains unallocated. `
        + "Spend with no eligible same-day revenue is not charged to another day or SKU.";
    }
    const pct = (n: number) =>
      metaTotalSpend > 0 ? `${((n / metaTotalSpend) * 100).toFixed(0)}%` : "";
    const lines = [
      `Of ${fmtINRCompact(metaTotalSpend)} spent, ` +
        `${fmtINRCompact(attributedSpend ?? 0)} reached an order — ${pct(attributedSpend ?? 0)}.`,
    ];
    const rest: string[] = [];
    if (noConversion > 0) {
      rest.push(`• ${fmtINRCompact(noConversion)} (${pct(noConversion)}) — the ad sold nothing yet`);
    }
    if (lag > 0) {
      rest.push(`• ${fmtINRCompact(lag)} (${pct(lag)}) — it sold, but not on the day it spent`);
    }
    if (adUnknown > 0) {
      rest.push(`• ${fmtINRCompact(adUnknown)} (${pct(adUnknown)}) — we have no record of the ad`);
    }
    if (rest.length) {
      lines.push("", `The other ${fmtINRCompact(untetheredSpend)} did not:`, ...rest);
    }
    return lines.join("\n");
  })();

  // Which step tied each ad to a product: asset, ad name, manual tag.
  // "untagged" ads have none and stay on the landing-page rule.
  const routes = placement?.routes ?? [];
  const routeTotal = routes.reduce((sum, r) => sum + r.spend, 0);
  const untagged = routes.find((r) => r.route === "untagged") ?? null;
  const ROUTE_LABEL: Record<string, string> = {
    asset: "by the asset code in the ad name",
    ad_name: "by the product code in the ad name",
    manual: "tagged by hand",
    untagged: "no product yet — placed by landing page until tagged",
  };
  const routesInfo = routes.length
    ? ["How each ad was tied to a product:",
        ...[...routes].sort((a, b) => b.spend - a.spend).map((r) =>
          `• ${fmtINRCompact(r.spend)} · ${fmtNumCompact(r.ads)} ads — ${ROUTE_LABEL[r.route] ?? r.route}`),
      ].join("\n")
    : undefined;

  /* Five emoji in rounded colour chips, each on its own bordered card.
     The chips carried no information -- purple for orders, teal for
     stock -- and the brief reserves colour for data and for a fired
     rule. The figures themselves are unchanged, basis lines included;
     only the boxes and the emoji are gone. "Drawn pictograms, never
     glyphs or emoji" is the brief's wording. */
  return (
    // Each figure in its own bordered tile, five across, with a colour
    // rail by group: orders, spend, revenue, new customers, stock.
    <div className="grid grid-cols-2 gap-2 md:grid-cols-3 xl:grid-cols-5">
      {([
        {
          label: isFractional ? "Attributed orders" : "Name matches",
          value: fmtNumCompact(totalCount),
          basis: isFractional ? "orders driven (LC UTM)" : "ads × SKU pairs",
        },
        {
          label: isFractional ? "Total ad spend" : "Named-ad spend",
          value: fmtINRCompact(totalSpend),
          basis: (
            <span title={isFractional ? untetheredInfo : undefined}>
              {isFractional
                ? attributedSpend !== null && attrRate !== null
                  ? `${fmtINRCompact(attributedSpend)} tied to an order (${attrRate.toFixed(0)}%)`
                    + (dayMatched ? " · same-day matching" : "")
                  : windowLabel
                : `${rows.length} loaded rows — does not add up`}
            </span>
          ),
        },
        ...(isFractional && placement
          ? [{
              label: "Meta orders",
              value: fmtNumCompact(placement.metaOrders),
              basis: (
                <span title={"Only an order that names its ad can carry spend. "
                  + `Orders with no ad id: ${fmtINRCompact(placement.unidentifiedRevenue)} in sales.`}>
                  {`${fmtNumCompact(placement.identified)} with an ad id`
                    + ` · ${fmtNumCompact(placement.metaOrders - placement.identified)} without`
                    + (placement.metaOrders > 0
                      ? ` (${(100 - (placement.identified / placement.metaOrders) * 100).toFixed(1)}%)`
                      : "")}
                </span>
              ),
            }]
          : []),
        ...(isFractional && untagged
          ? [{
              label: "Needs a product tag",
              value: `${fmtNumCompact(untagged.ads)} ads`,
              basis: (
                <span title={routesInfo}>
                  {`${fmtINRCompact(untagged.spend)} of spend`
                    + (routeTotal > 0 ? ` (${((untagged.spend / routeTotal) * 100).toFixed(0)}%)` : "")}
                </span>
              ),
            }]
          : []),
        ...(isFractional && placement?.paidRevenue != null && placement.totalRevenue != null
          ? [
              {
                label: "Paid revenue",
                value: fmtINRCompact(placement.paidRevenue),
                basis: (
                  <span title="Product sales in orders that name a Meta ad, at list price.">
                    {placement.totalRevenue > 0
                      ? `${((placement.paidRevenue / placement.totalRevenue) * 100).toFixed(0)}% of total revenue`
                      : "from Meta ad orders"}
                  </span>
                ),
              },
              {
                label: "Total revenue",
                value: fmtINRCompact(placement.totalRevenue),
                basis: (
                  <span title="Product sales in every order of the period, whatever brought it, at list price.">
                    all orders, every source
                  </span>
                ),
              },
            ]
          : []),
        { label: "NCP", value: fmtNumCompact(totalNcp), basis: windowLabel },
        {
          label: "Cost / NCP (blended)",
          value: blendedCostPerNcp !== null ? fmtINRCompact(blendedCostPerNcp) : "—",
          basis: windowLabel,
        },
        {
          label: "Units in stock",
          value: fmtNumCompact(totalStock),
          /* Stock is only ever as fresh as the last Shopify products
             ingest (daily cron). Showing the as-of stamp stops a stale
             ingest from reading as a real stock movement. */
          basis: inventoryAsOf
            ? `${totalAvailable}/${totalVariants} variants · as of ${inventoryAsOf}`
            : `${totalAvailable}/${totalVariants} variants available`,
        },
        {
          label: "Avg DoQ",
          value: doqs.length ? (totalDoq / doqs.length).toFixed(1) : "—",
          basis: (
            <span title="DoQ is the units a product sells per day over the trailing 30 days. This is the plain average of the DoQ column across the products listed.">
              {`units a day per product · ${doqs.length} products · ${fmtNumCompact(totalDoq)} a day in all`}
            </span>
          ),
        },
      ] as { label: string; value: string; basis?: React.ReactNode }[]).map((f) => (
        // The dashboard's own figure tile (Creative Testing's): square, flat,
        // no shadow; the group colour is a rule on the top edge.
        <div key={f.label} className="border border-border-primary bg-bg-white px-3 py-2.5"
             style={{ borderTopColor: KPI_TONE[f.label] ?? CATEGORICAL_PALETTE[0], borderTopWidth: 2 }}>
          <div className="text-[10px] font-semibold uppercase tracking-[0.07em] text-text-tertiary">{f.label}</div>
          <div className="mt-1 text-[20px] font-medium leading-none tabular-nums text-text-primary">{f.value}</div>
          {f.basis && <div className="mt-1.5 text-[11px] text-text-tertiary">{f.basis}</div>}
        </div>
      ))}
    </div>
  );
}
