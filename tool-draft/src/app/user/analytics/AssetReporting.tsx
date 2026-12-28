"use client";

/**
 * Asset Reporting — every asset placed by one flow of questions.
 *
 * The asset is judged as ONE ad (all its ads combined, the API's
 * `overall` basis) and asked, in order: enough reach, does it sell, does
 * it bring cheap new visits. The tabs are the results of that flow, each
 * with its definition and live count; the flow chart itself sits behind
 * a disclosure. Opening an asset shows its benchmark scorecard. Same
 * endpoint, cards and drawer as Asset Analysis.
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

/** The six results of the flow. `values` are the framework's stored
 *  names; "No result" is the two that never reached a verdict. */
const RESULTS = [
  { key: "iw", x: 70, name: "Incremental Winner", rule: "Reach, sells, cheap new visits", sub: ["Sells and brings", "cheap new visits"], values: ["Incremental Winner"], ink: "#2F6B3A" },
  { key: "w", x: 210, name: "Winner", rule: "Reach and sells", sub: ["Sells"], values: ["Winner"], ink: "#2F6B3A" },
  { key: "p0", x: 350, name: "P0", rule: "Reach and cheap new visits, no sales", sub: ["Pre-click winner,", "no sales yet"], values: ["P0 analysis"], ink: "#1D4E89" },
  { key: "p1", x: 490, name: "P1", rule: "Reach, but no sales and no cheap visits", sub: ["Failed result"], values: ["P1 analysis"], ink: "#9E0C24" },
  { key: "p2", x: 690, name: "P2", rule: "No reach yet, ROAS ≥ 3.0", sub: ["Some signal,", "result awaited"], values: ["P2 analysis"], ink: "#8E6608" },
  { key: "none", x: 830, name: "No result", rule: "No reach and no sales signal", sub: ["Not enough data,", "or nothing to show"], values: ["Result Awaited", "Discarded"], ink: "#6B7280" },
] as const;
type ResultKey = (typeof RESULTS)[number]["key"];
const ALL: ResultKey[] = RESULTS.map((r) => r.key);

const QUESTIONS: [number, number, number, string, string][] = [
  // x, y, width, question, rule
  [410, 96, 220, "1. Enough reach?", "Impressions ≥ 50,000"],
  [160, 200, 240, "2. Does it sell?", "ROAS ≥ 3.0, or cost per new customer ≤ ₹525"],
  [670, 200, 180, "Early sales signal?", "ROAS ≥ 3.0"],
  [45, 310, 190, "3. Cheap new visits?", "Cost per first-time visit ≤ ₹12"],
  [325, 310, 190, "3. Cheap new visits?", "Cost per first-time visit ≤ ₹12"],
];
const EDGES = [
  "M520 54 V96", "M520 144 V172 H280 V200", "M520 172 H760 V200",
  "M280 252 V282 H140 V310", "M280 282 H420 V310",
  "M140 362 V396 H70 V430", "M140 396 H210 V430",
  "M420 362 V396 H350 V430", "M420 396 H490 V430",
  "M760 252 V396 H690 V430", "M760 396 H830 V430", "M450 548 V570",
];

export function AssetReporting() {
  const [product, setProduct] = useState("");
  const [picked, setPicked] = useState<ResultKey | "all">("all");
  const [open, setOpen] = useState<AssetAnalysisRow | null>(null);
  const [response, setResponse] = useState<{ params: AssetAnalysisParams; data: AssetAnalysisResponse | null; error: string | null } | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const closeDrawer = useCallback(() => setOpen(null), []);
  const result = RESULTS.find((r) => r.key === picked);
  const params = useMemo<AssetAnalysisParams>(() => ({
    basis: "overall", product: product || undefined, result: result?.values.join(","), limit: 200,
  }), [product, result]);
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
  const counts = (data ?? (response?.params.product === params.product ? response?.data : null))?.result_counts;
  const n = (key: ResultKey) => counts
    ? RESULTS.find((r) => r.key === key)!.values.reduce((sum, v) => sum + (counts[v]?.count ?? 0), 0) : null;
  const add = (...keys: ResultKey[]) => counts ? keys.reduce((sum, k) => sum + (n(k) ?? 0), 0) : null;
  const show = (v: number | null) => (v == null ? "—" : nf.format(v));
  const edgeLabels: [number, number, string][] = [
    [400, 166, `Yes · ${show(add("iw", "w", "p0", "p1"))}`], [640, 166, `No · ${show(add("p2", "none"))}`],
    [210, 276, `Yes · ${show(add("iw", "w"))}`], [350, 276, `No · ${show(add("p0", "p1"))}`],
    [105, 390, "Yes"], [175, 390, "No"], [385, 390, "Yes"], [455, 390, "No"], [725, 390, "Yes"], [795, 390, "No"],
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
      <p className="text-[12px] text-text-secondary">Each asset is judged on all its ads combined, lifetime, and lands in one result. Pick a result to list its assets; open an asset to see its benchmark scorecard.</p>

      {error && <div role="alert" className="border border-error-mid bg-error-bg p-3 text-sm text-error-text">{error}</div>}

      <div role="tablist" aria-label="Result" className="grid grid-cols-2 gap-2 sm:grid-cols-4 xl:grid-cols-7">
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
        <summary className="w-fit cursor-pointer py-1 hover:text-text-primary focus-visible:outline-2">How a result is decided</summary>
        <div className="mt-2 overflow-x-auto border border-border-primary bg-bg-white p-3">
        <svg viewBox="0 0 900 624" className="block h-auto w-full min-w-[760px] text-text-primary" role="group"
          aria-label="Result flow: reach, then sales, then cheap new visits.">
          <defs>
            <marker id="ar-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">
              <path d="M0 0 L10 5 L0 10 z" fill="currentColor" opacity=".55" />
            </marker>
          </defs>
          {EDGES.map((d) => <path key={d} d={d} fill="none" stroke="currentColor" strokeOpacity=".55" strokeWidth="1.2" markerEnd="url(#ar-arrow)" />)}
          <path d="M70 526 V548 H830 V526 M210 526 V548 M350 526 V548 M490 526 V548 M690 526 V548" fill="none" stroke="currentColor" strokeOpacity=".55" strokeWidth="1.2" />
          {edgeLabels.map(([x, y, label]) => <text key={`${x}-${y}`} x={x} y={y} textAnchor="middle" fontSize="11" fill="currentColor" opacity=".7">{label}</text>)}

          <rect x="400" y="10" width="240" height="44" rx="22" fill="none" stroke="currentColor" strokeWidth="1.2" />
          <text x="520" y="29" textAnchor="middle" fontSize="12.5" fontWeight="600" fill="currentColor">Asset, all its ads combined</text>
          <text x="520" y="45" textAnchor="middle" fontSize="11" fill="currentColor" opacity=".7">{show(add(...ALL))} assets</text>

          {QUESTIONS.map(([x, y, w, q, rule]) => <g key={`${x}-${y}`}>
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
              <rect x={r.x - 64} y="430" width="128" height="96" rx="8" fill={r.ink} fillOpacity={on ? 0.28 : 0.1} stroke={r.ink} strokeWidth={on ? 2.6 : 1.3} />
              <text x={r.x} y="452" textAnchor="middle" fontSize="12.5" fontWeight="600" fill="currentColor">{r.name}</text>
              {r.sub.map((line, i) => <text key={line} x={r.x} y={470 + i * 14} textAnchor="middle" fontSize="11" fill="currentColor" opacity=".7">{line}</text>)}
              <text x={r.x} y="514" textAnchor="middle" fontSize="13" fontWeight="600" fill="currentColor" className="font-mono">{show(n(r.key))}</text>
            </g>;
          })}

          <rect x="6" y="570" width="888" height="44" rx="8" fill="none" stroke="currentColor" strokeWidth="1.2" />
          <text x="450" y="589" textAnchor="middle" fontSize="12.5" fontWeight="600" fill="currentColor">4. Benchmark scorecard</text>
          <text x="450" y="605" textAnchor="middle" fontSize="11" fill="currentColor" opacity=".7">Open any asset: 12 checks on attention, click, delivery and sales, each marked pass or fail</text>
        </svg>
      </div>
      </details>

      <div className="flex flex-wrap items-baseline gap-3 border-b border-border-primary pb-2">
        <h3 className="text-[15px] font-semibold text-text-primary">{result ? `${result.name} · ${result.sub.join(" ")}` : "All assets"}</h3>
        <span role="status" className="text-[12px] text-text-secondary">
          {loading ? "Loading…" : `Showing ${nf.format(data?.rows.length ?? 0)} of ${nf.format(data?.total ?? 0)} assets, highest spend first`}
        </span>
      </div>
      {!loading && data?.rows.length === 0 && <p className="py-5 text-[13px] text-text-tertiary">No assets in this result.</p>}
      <div className="grid grid-cols-2 gap-4 md:grid-cols-3 xl:grid-cols-4">
        {(data?.rows ?? []).map((r) => <AssetCard key={r.asset_id} r={r} onOpen={() => setOpen(r)} showPreview />)}
      </div>
      {data && data.rows.length < data.total && (
        <button type="button" disabled={loadingMore} onClick={loadMore}
          className="self-start border border-border-primary px-3 py-2 text-[12px] text-text-secondary hover:bg-bg-surface disabled:cursor-wait">
          {loadingMore ? "Loading more…" : "Load more assets"}
        </button>
      )}
      {open && <AssetAnalysisDrawer key={open.asset_id} row={open} onClose={closeDrawer} scorecard />}
    </div>
  );
}
