"use client";

/**
 * Asset Reporting — every asset placed by one flow of questions.
 *
 * The asset is judged as ONE ad (all its ads combined, the API's
 * `overall` basis) and asked, in order: enough impressions, does it
 * sell, does it bring cheap new visits; below the impression floor,
 * is there a purchase signal and is it still being tested. The tabs are
 * the results of that flow; its limits are editable here and travel
 * with the request. An asset over the floor opens with its benchmark
 * scorecard. Same endpoint, cards and drawer as Asset Analysis.
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ApiError, fetchAssetAnalysis,
  type AssetAnalysisParams, type AssetAnalysisResponse, type AssetAnalysisRow,
} from "@/lib/api";
import { FilterRule, FilterCell, filterControlClass } from "./SectionChrome";
import { AssetCard } from "./AssetAnalysis";
import { AssetAnalysisDrawer } from "./AssetAnalysisDrawer";

const nf = new Intl.NumberFormat("en-IN");

/** The limits of the flow; the API's own defaults. */
const DEFAULTS = { min_impressions: 50000, roas: 3, ncp_cost: 525, signal_ncp_cost: 550, visit_cost: 12, test_days: 14 };
type Limits = typeof DEFAULTS;
const LIMIT_FIELDS: [keyof Limits, string][] = [
  ["min_impressions", "Impressions needed"], ["roas", "ROAS"], ["ncp_cost", "Cost per new customer, ₹"],
  ["signal_ncp_cost", "P2 cost per new customer, ₹"], ["visit_cost", "Cost per first-time visit, ₹"],
  ["test_days", "Result awaited, days"],
];

type ResultKey = "iw" | "w" | "p0" | "p1" | "p2" | "awaited" | "none";
/** The seven results of the flow. `values` are the framework's stored names. */
const results = (l: Limits): { key: ResultKey; x: number; name: string; rule: string; sub: string[]; values: string[]; ink: string }[] => [
  { key: "iw", x: 66, name: "Incremental Winner", rule: "Impressions, sells, cheap new visits", sub: ["More new-customer", "sales, net new reach"], values: ["Incremental Winner"], ink: "#2F6B3A" },
  { key: "w", x: 204, name: "Winner", rule: "Impressions and sells", sub: ["Sells"], values: ["Winner"], ink: "#2F6B3A" },
  { key: "p0", x: 342, name: "P0", rule: "Impressions and cheap new visits, no sales", sub: ["Pre-click winner,", "post-click issue"], values: ["P0 analysis"], ink: "#1D4E89" },
  { key: "p1", x: 480, name: "P1", rule: "Impressions, but no sales and no cheap visits", sub: ["Failed result"], values: ["P1 analysis"], ink: "#9E0C24" },
  { key: "p2", x: 618, name: "P2", rule: `Under ${nf.format(l.min_impressions)} impressions, ROAS ≥ ${l.roas} or new customer ≤ ₹${nf.format(l.signal_ncp_cost)}`, sub: ["Signal, not enough", `data. Over ${l.test_days} days:`, "retest"], values: ["P2 analysis"], ink: "#8E6608" },
  { key: "awaited", x: 756, name: "Result Awaited", rule: `No signal yet, newest ad within ${l.test_days} days`, sub: [`Within ${l.test_days} days,`, "no signal yet"], values: ["Result Awaited"], ink: "#6B7280" },
  { key: "none", x: 894, name: "No result", rule: `No signal in ${l.test_days} days`, sub: ["No result", `in ${l.test_days} days`], values: ["Discarded"], ink: "#6B7280" },
];
const ALL: ResultKey[] = ["iw", "w", "p0", "p1", "p2", "awaited", "none"];

const questions = (l: Limits): [number, number, number, string, string][] => {
  const sells = `ROAS ≥ ${l.roas}, or cost per new customer ≤ ₹`;
  const visits = `Cost per first-time visit ≤ ₹${nf.format(l.visit_cost)}`;
  return [ // x, y, width, question, rule
    [388, 96, 220, "1. Enough impressions?", `Impressions ≥ ${nf.format(l.min_impressions)}`],
    [153, 200, 240, "2. Does it sell?", sells + nf.format(l.ncp_cost)],
    [597, 200, 250, "2. Any purchase signal?", sells + nf.format(l.signal_ncp_cost)],
    [40, 310, 190, "3. Cheap new visits?", visits],
    [316, 310, 190, "3. Cheap new visits?", visits],
    [735, 310, 180, "3. Still being tested?", `Newest ad within ${l.test_days} days`],
  ];
};
const EDGES = [
  "M498 54 V96", "M498 144 V172 H273 V200", "M498 172 H722 V200",
  "M273 252 V282 H135 V310", "M273 282 H411 V310",
  "M135 362 V396 H66 V430", "M135 396 H204 V430",
  "M411 362 V396 H342 V430", "M411 396 H480 V430",
  "M722 252 V282 H618 V430", "M722 282 H825 V310",
  "M825 362 V396 H756 V430", "M825 396 H894 V430", "M273 560 V582",
];

export function AssetReporting() {
  const [product, setProduct] = useState("");
  const [picked, setPicked] = useState<ResultKey | "all">("all");
  const [open, setOpen] = useState<AssetAnalysisRow | null>(null);
  const [response, setResponse] = useState<{ params: AssetAnalysisParams; data: AssetAnalysisResponse | null; error: string | null } | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const closeDrawer = useCallback(() => setOpen(null), []);
  const [limits, setLimits] = useState(DEFAULTS);
  const [now] = useState(() => Date.now());
  const RESULTS = useMemo(() => results(limits), [limits]);
  const result = RESULTS.find((r) => r.key === picked);
  const params = useMemo<AssetAnalysisParams>(() => ({
    basis: "overall", product: product || undefined, result: result?.values.join(","), limit: 200,
    // P2 is a retest queue: the most-served, most-converting first.
    sort: picked === "p2" ? "impressions" : undefined,
    ...(limits === DEFAULTS ? {} : limits),
  }), [product, result, picked, limits]);
  const stale = (r: AssetAnalysisRow) => picked === "p2" && r.last_tested != null
    && now - new Date(r.last_tested).getTime() > limits.test_days * 864e5;
  const data = response?.params === params ? response.data : null;
  const error = response?.params === params ? response.error : null;
  const loading = response?.params !== params;

  useEffect(() => {
    let live = true;
    fetchAssetAnalysis(params)
      .then((d) => { if (live) setResponse({ params, data: d, error: null }); })
      .catch((e: unknown) => {
        if (live) setResponse({ params, data: null, error: e instanceof ApiError ? e.message : "Could not reach the analytics backend." });
      });
    return () => { live = false; };
  }, [params]);

  async function loadMore() {
    if (!data || loadingMore) return;
    setLoadingMore(true);
    try {
      const next = await fetchAssetAnalysis({ ...params, offset: data.rows.length });
      // Dropped if the filters moved on while this page was loading.
      setResponse((prev) => prev?.params === params && prev.data
        ? { ...prev, data: { ...prev.data, rows: [...prev.data.rows, ...next.rows] } } : prev);
    } catch (e) {
      setResponse((prev) => prev?.params === params ? { ...prev, error: e instanceof ApiError ? e.message : "Could not load more assets." } : prev);
    } finally {
      setLoadingMore(false);
    }
  }

  // The last counts stay on the chart while the next result's list loads.
  const counts = (data ?? (response?.params.product === params.product && response?.params.roas === params.roas ? response?.data : null))?.result_counts;
  const n = (key: ResultKey) => counts
    ? RESULTS.find((r) => r.key === key)!.values.reduce((sum, v) => sum + (counts[v]?.count ?? 0), 0) : null;
  const add = (...keys: ResultKey[]) => counts ? keys.reduce((sum, k) => sum + (n(k) ?? 0), 0) : null;
  const show = (v: number | null) => (v == null ? "—" : nf.format(v));
  const edgeLabels: [number, number, string][] = [
    [385, 166, `Yes · ${show(add("iw", "w", "p0", "p1"))}`], [610, 166, `No · ${show(add("p2", "awaited", "none"))}`],
    [204, 276, `Yes · ${show(add("iw", "w"))}`], [342, 276, `No · ${show(add("p0", "p1"))}`],
    [100, 390, "Yes"], [170, 390, "No"], [376, 390, "Yes"], [446, 390, "No"],
    [664, 276, `Yes · ${show(n("p2"))}`], [778, 276, `No · ${show(add("awaited", "none"))}`],
    [786, 390, `Yes · ${show(n("awaited"))}`], [864, 390, `No · ${show(n("none"))}`],
  ];

  return (
    <div className="flex flex-col gap-3">
      <FilterRule
        actions={<span className="font-mono text-[11.5px] text-text-tertiary">
          {counts ? `${show(add(...ALL))} assets` : "loading…"}
        </span>}
      >
        <FilterCell label="Product" htmlFor="ar-product">
          <select id="ar-product" value={product} onChange={(e) => setProduct(e.target.value)} className={`${filterControlClass} min-w-[8rem]`}>
            <option value="">All products</option>
            {(data?.products ?? (product ? [product] : [])).map((sku) => <option key={sku} value={sku}>{sku}</option>)}
          </select>
        </FilterCell>
      </FilterRule>
      <p className="text-[12px] text-text-secondary">Each asset is judged on all its ads combined, lifetime, and lands in one result. Pick a result to list its assets; an asset with enough impressions opens with its benchmark scorecard.</p>

      {error && <div role="alert" className="border border-error-mid bg-error-bg p-3 text-sm text-error-text">{error}</div>}

      <div role="tablist" aria-label="Result" className="grid grid-cols-2 gap-2 sm:grid-cols-4 xl:grid-cols-8">
        {([{ key: "all", name: "All assets", rule: "Every result", ink: "#111111" }, ...RESULTS] as const).map((r) => {
          const on = r.key === picked;
          return (
            <button key={r.key} type="button" role="tab" aria-selected={on} onClick={() => setPicked(r.key)}
              className={`flex flex-col overflow-hidden border bg-bg-white text-left transition-colors hover:border-text-tertiary focus-visible:outline-2 focus-visible:outline-text-primary ${
                on ? "border-text-primary" : "border-border-primary"}`}>
              <div className="w-full shrink-0" style={{ height: 3, backgroundColor: r.ink }} />
              <div className="px-3 py-2.5">
                <div className="text-[10px] font-semibold uppercase leading-[1.35] tracking-[0.07em] text-text-tertiary">{r.name}</div>
                <div className="mt-1 text-[24px] font-medium leading-none tabular-nums text-text-primary">{show(r.key === "all" ? add(...ALL) : n(r.key))}</div>
                <div className="mt-1.5 text-[11px] leading-[1.4] text-text-secondary">{r.rule}</div>
              </div>
            </button>
          );
        })}
      </div>

      <details className="text-[12px] text-text-secondary">
        <summary className="w-fit cursor-pointer py-1 hover:text-text-primary focus-visible:outline-2">Limits{limits === DEFAULTS ? "" : " · changed"}</summary>
        {/* Keyed on the applied limits so Reset refills the inputs. */}
        <form key={JSON.stringify(limits)} className="mt-2 flex flex-wrap items-end gap-3 border border-border-primary bg-bg-white p-3"
          onSubmit={(e) => {
            e.preventDefault();
            const form = new FormData(e.currentTarget);
            setLimits(Object.fromEntries(LIMIT_FIELDS.map(([k]) => [k, Math.max(0, Number(form.get(k)) || 0)])) as Limits);
          }}>
          {LIMIT_FIELDS.map(([k, label]) => <label key={k} className="flex flex-col gap-1 text-[11px] text-text-secondary">
            {label}
            <input name={k} type="number" min="0" step="any" required defaultValue={limits[k]} className={`${filterControlClass} w-[9rem]`} />
          </label>)}
          <button type="submit" className="border border-text-primary bg-text-primary px-3 py-2 text-[12px] text-bg-white">Apply</button>
          <button type="button" onClick={() => setLimits(DEFAULTS)} disabled={limits === DEFAULTS}
            className="border border-border-primary px-3 py-2 text-[12px] text-text-secondary hover:bg-bg-surface disabled:opacity-50">Reset</button>
          <p className="basis-full text-[11px] text-text-tertiary">Changes apply to this page for you, until it is reloaded. Other sections keep the standard limits.</p>
        </form>
      </details>

      <details className="text-[12px] text-text-secondary">
        <summary className="w-fit cursor-pointer py-1 hover:text-text-primary focus-visible:outline-2">How a result is decided</summary>
        <div className="mt-2 overflow-x-auto border border-border-primary bg-bg-white p-3">
        <svg viewBox="0 0 960 636" className="block h-auto w-full min-w-[820px] text-text-primary" role="group"
          aria-label="Result flow: impressions, then sales and cheap new visits; below the impression floor, a purchase signal, then whether it is still being tested.">
          <defs>
            <marker id="ar-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">
              <path d="M0 0 L10 5 L0 10 z" fill="currentColor" opacity=".55" />
            </marker>
          </defs>
          {EDGES.map((d) => <path key={d} d={d} fill="none" stroke="currentColor" strokeOpacity=".55" strokeWidth="1.2" markerEnd="url(#ar-arrow)" />)}
          <path d="M66 538 V560 H480 V538 M204 538 V560 M342 538 V560" fill="none" stroke="currentColor" strokeOpacity=".55" strokeWidth="1.2" />
          {edgeLabels.map(([x, y, label]) => <text key={`${x}-${y}`} x={x} y={y} textAnchor="middle" fontSize="11" fill="currentColor" opacity=".7">{label}</text>)}

          <rect x="378" y="10" width="240" height="44" rx="22" fill="none" stroke="currentColor" strokeWidth="1.2" />
          <text x="498" y="29" textAnchor="middle" fontSize="12.5" fontWeight="600" fill="currentColor">Asset, all its ads combined</text>
          <text x="498" y="45" textAnchor="middle" fontSize="11" fill="currentColor" opacity=".7">{show(add(...ALL))} assets</text>

          {questions(limits).map(([x, y, w, q, rule]) => <g key={`${x}-${y}`}>
            <rect x={x} y={y} width={w} height="52" rx="6" fill="none" stroke="currentColor" strokeWidth="1.2" />
            <text x={x + w / 2} y={y + 21} textAnchor="middle" fontSize="12.5" fontWeight="600" fill="currentColor">{q}</text>
            <text x={x + w / 2} y={y + 39} textAnchor="middle" fontSize="11" fill="currentColor" opacity=".7">{rule}</text>
          </g>)}

          {RESULTS.map((r) => {
            const on = r.key === picked;
            return <g key={r.key} role="button" tabIndex={0} aria-pressed={on}
              aria-label={`${r.name}: ${show(n(r.key))} assets. Show these assets.`}
              onClick={() => setPicked(r.key)}
              onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setPicked(r.key); } }}
              className="cursor-pointer outline-none [&:focus-visible>rect]:stroke-[3] [&:hover>rect]:[fill-opacity:.22]">
              <rect x={r.x - 64} y="430" width="128" height="108" rx="8" fill={r.ink} fillOpacity={on ? 0.28 : 0.1} stroke={r.ink} strokeWidth={on ? 2.6 : 1.3} />
              <text x={r.x} y="452" textAnchor="middle" fontSize="12.5" fontWeight="600" fill="currentColor">{r.name}</text>
              {r.sub.map((line, i) => <text key={line} x={r.x} y={470 + i * 14} textAnchor="middle" fontSize="11" fill="currentColor" opacity=".7">{line}</text>)}
              <text x={r.x} y="526" textAnchor="middle" fontSize="13" fontWeight="600" fill="currentColor" className="font-mono">{show(n(r.key))}</text>
            </g>;
          })}

          <rect x="2" y="582" width="956" height="44" rx="8" fill="none" stroke="currentColor" strokeWidth="1.2" />
          <text x="480" y="601" textAnchor="middle" fontSize="12.5" fontWeight="600" fill="currentColor">4. Benchmark scorecard, for assets with enough impressions</text>
          <text x="480" y="617" textAnchor="middle" fontSize="11" fill="currentColor" opacity=".7">Open the asset: 12 checks on attention, click, delivery and sales. It passes when at least 3 are met.</text>
        </svg>
      </div>
      </details>

      <div className="flex flex-wrap items-baseline gap-3 border-b border-border-primary pb-2">
        <h3 className="text-[15px] font-semibold text-text-primary">{result ? `${result.name} · ${result.sub.join(" ")}` : "All assets"}</h3>
        <span role="status" className="text-[12px] text-text-secondary">
          {loading ? "Loading…" : `Showing ${nf.format(data?.rows.length ?? 0)} of ${nf.format(data?.total ?? 0)} assets, ${picked === "p2" ? "most impressions first, then purchases" : "highest spend first"}`}
        </span>
      </div>
      {picked === "p0" && <p className="max-w-[80ch] text-[12px] leading-relaxed text-text-secondary">The messaging and angle work, and Meta is taking the data well: the problem is after the click. Check the post-click funnel for poor or bot traffic, then the landing page: a message or offer that does not match the content, or stock that has run out.</p>}
      {picked === "p2" && <p className="max-w-[80ch] text-[12px] leading-relaxed text-text-secondary">A purchase signal on too small a test. An asset last tested over {limits.test_days} days ago is marked Retest: a prime candidate for a new test.</p>}
      {!loading && data?.rows.length === 0 && <p className="py-5 text-[13px] text-text-tertiary">No assets in this result.</p>}
      <div className="grid grid-cols-2 gap-4 md:grid-cols-3 xl:grid-cols-4">
        {(data?.rows ?? []).map((r) => <AssetCard key={r.asset_id} r={r} onOpen={() => setOpen(r)} showPreview note={stale(r) ? "Retest" : undefined} />)}
      </div>
      {data && data.rows.length < data.total && (
        <button type="button" disabled={loadingMore} onClick={loadMore}
          className="self-start border border-border-primary px-3 py-2 text-[12px] text-text-secondary hover:bg-bg-surface disabled:cursor-wait">
          {loadingMore ? "Loading more…" : "Load more assets"}
        </button>
      )}
      {open && <AssetAnalysisDrawer key={open.asset_id} row={open} onClose={closeDrawer} scorecard={open.impressions >= limits.min_impressions} />}
    </div>
  );
}
