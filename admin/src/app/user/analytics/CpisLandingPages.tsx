"use client";

import { useEffect, useState } from "react";
import { ApiError, fetchCpisLandingPages, type ProductLandingResponse, type ProductLandingRow } from "@/lib/api";

const inr = (v: number) => `₹${Math.round(v).toLocaleString("en-IN")}`;
const num = (v: number | null) => (v === null ? "—" : Math.round(v).toLocaleString("en-IN"));
/** A ratio, or a dash when its denominator is zero or missing: never a made-up 0. */
const div = (a: number | null, b: number | null) => (a === null || !b ? null : a / b);
const pct = (v: number | null) => (v === null ? "—" : `${(v * 100).toFixed(2)}%`);
const day = (iso: string) => new Date(iso + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });

// Decision status by meaning: a call, a hold, or not enough to say.
const STATUS: Record<string, string> = {
  Recommended: "bg-success-bg text-success-text",
  "One destination": "bg-info-bg text-info-text",
  "No clear winner": "bg-warning-bg text-warning-text",
  "Insufficient data": "bg-bg-muted text-text-secondary",
};

/** What kind of page a landing URL is, from its path. */
type PageType = "Product" | "Collection" | "Other";
const TYPES: PageType[] = ["Collection", "Product", "Other"];
const pageType = (page: string): PageType =>
  page.startsWith("/products/") ? "Product" : page.startsWith("/collections/") ? "Collection" : "Other";
const TYPE_NOTE: Record<PageType, string> = {
  Collection: "a list of products",
  Product: "one product's own page",
  Other: "home page and anything else",
};
const SUMS = ["ads", "spend", "impressions", "outbound_clicks", "atc", "checkouts", "purchases", "value"] as const;
/** The rows of one page type added up, so the three kinds can be read against each other. */
function subtotal(label: string, rows: ProductLandingRow[]): ProductLandingRow {
  const t = { page: label, standing: "", lpv: rows.some((r) => r.lpv !== null) ? 0 : null } as ProductLandingRow;
  for (const k of SUMS) t[k] = rows.reduce((a, r) => a + r[k], 0);
  if (t.lpv !== null) t.lpv = rows.reduce((a, r) => a + (r.lpv ?? 0), 0);
  return t;
}

const th = "sticky top-0 whitespace-nowrap bg-bg-base px-3 py-3 text-right";
const td = "whitespace-nowrap px-3 py-2.5 text-right font-mono text-[12px] tabular-nums";

function Row({ r, kind }: { r: ProductLandingRow; kind: "total" | "group" | "page" | "exception" }) {
  const cpa = div(r.spend, r.purchases), roas = div(r.value, r.spend);
  return (
    <tr className={`border-b border-border-soft ${kind === "total" ? "bg-bg-surface font-semibold" : kind === "group" ? "bg-bg-base font-semibold" : kind === "exception" ? "text-text-tertiary" : ""}`}>
      <td className={`min-w-[320px] max-w-[440px] py-2.5 pr-4 text-left text-[12px] ${kind === "page" ? "pl-8" : "pl-4"}`}>
        {kind === "page"
          ? <a href={`https://saadaa.in${r.page}`} target="_blank" rel="noreferrer" className="break-all font-mono underline decoration-border-primary underline-offset-2 hover:decoration-text-primary">{r.page}</a>
          : <span>{kind === "total" ? `${r.page} · all ads` : r.page}</span>}
      </td>
      <td className={td}>{num(r.ads)}</td>
      <td className={td}>{inr(r.spend)}</td>
      <td className={td}>{num(r.outbound_clicks)}</td>
      <td className={td}>{num(r.lpv)}</td>
      <td className={td}>{num(r.atc)}</td>
      <td className={td}>{num(r.checkouts)}</td>
      <td className={td}>{num(r.purchases)}</td>
      <td className={td}>{pct(div(r.purchases, r.lpv))}</td>
      <td className={td}>{cpa === null ? "—" : inr(cpa)}</td>
      <td className={td}>{roas === null ? "—" : `${roas.toFixed(2)}x`}</td>
      <td className="whitespace-nowrap px-3 py-2.5 text-left text-[11px]">
        {kind === "exception" ? "Not compared" : r.standing || (kind === "total" || kind === "group" ? "" : "Compared")}
      </td>
    </tr>
  );
}

/** One product's ads by landing page, and which page to send its ads to. */
export function CpisLandingPages({ masterSku }: { masterSku: string }) {
  const [data, setData] = useState<ProductLandingResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [only, setOnly] = useState<"All" | PageType>("All");
  useEffect(() => {
    let live = true;
    fetchCpisLandingPages(masterSku)
      .then((d) => live && setData(d))
      .catch((e: unknown) => live && setError(e instanceof ApiError ? e.message : "Could not load the landing pages."));
    return () => { live = false; };
  }, [masterSku]);

  if (error) return <div className="m-4 rounded-md border border-error-mid bg-error-bg p-3 text-sm text-error-text">{error}</div>;
  if (!data) return <p className="p-6 text-center text-sm text-text-secondary">Loading landing pages…</p>;
  const { decision: d, rules } = data;
  const byType = TYPES.map((t) => ({ type: t, rows: data.pages.filter((p) => pageType(p.page) === t) })).filter((g) => g.rows.length);
  const shown = byType.filter((g) => only === "All" || g.type === only);

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex flex-col gap-1.5 border-b border-border-primary px-5 py-3">
        <div className="flex flex-wrap items-center gap-2">
          <span className={`rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${STATUS[d.status] ?? STATUS["Insufficient data"]}`}>{d.status}</span>
          {d.status !== "Insufficient data" && d.status !== "No clear winner" && d.page && (
            <span className="break-all font-mono text-[12px] font-semibold text-text-primary">{d.page}</span>
          )}
          {d.status === "Recommended" && d.runner_up && <span className="text-[11px] text-text-secondary">over <span className="font-mono">{d.runner_up}</span></span>}
        </div>
        <p className="text-[12px] text-text-secondary">{d.reason}</p>
        <p className="text-[11px] text-text-tertiary">
          {day(data.from_date)} to {day(data.to_date)} · Meta-reported website events · {data.pages.length} page{data.pages.length === 1 ? "" : "s"}
          {data.coverage !== null && ` · ${(data.coverage * 100).toFixed(1)}% of spend on a known page`}
          {data.total.lpv === null && " · landing page views not loaded yet for this period"}
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2 border-b border-border-primary bg-bg-base px-5 py-2.5">
        <span className="text-[10px] font-semibold uppercase tracking-wider text-text-tertiary">Page type</span>
        <div className="flex overflow-hidden rounded-md border border-border-primary" role="tablist" aria-label="Page type">
          {(["All", ...byType.map((g) => g.type)] as const).map((t) => {
            const n = t === "All" ? data.pages.length : byType.find((g) => g.type === t)!.rows.length;
            return (
              <button key={t} role="tab" aria-selected={only === t} onClick={() => setOnly(t)}
                      className={`px-3 py-1 text-[12px] font-medium transition-colors ${
                        only === t ? "bg-text-primary text-white" : "bg-white text-text-secondary hover:bg-bg-surface hover:text-text-primary"}`}>
                {t === "All" ? "All" : `${t} pages`} ({n})
              </button>
            );
          })}
        </div>
        <span className="text-[11px] text-text-tertiary">Read from the landing URL: /collections/… is a collection, /products/… a product, anything else is Other.</span>
      </div>
      <div className="flex-1 overflow-auto">
        <table className="w-full min-w-[1320px] text-left text-sm">
          <thead>
            <tr className="border-b border-border-primary bg-bg-base text-[10px] font-semibold uppercase tracking-wider text-text-secondary">
              <th className="sticky top-0 bg-bg-base px-4 py-3">Landing page</th>
              <th className={th}>Ads</th><th className={th}>Spend</th><th className={th}>Outbound clicks</th>
              <th className={th}>Landing page views</th><th className={th}>Adds to cart</th><th className={th}>Checkout starts</th>
              <th className={th}>Purchases</th>
              <th className={th} title="Purchases ÷ landing page views">Purchase rate</th>
              <th className={th} title="Spend ÷ purchases">Purchase CPA</th>
              <th className={th} title="Purchase value ÷ spend">Purchase ROAS</th>
              <th className="sticky top-0 bg-bg-base px-3 py-3 text-left">Decision</th>
            </tr>
          </thead>
          <tbody>
            {only === "All" && <Row r={data.total} kind="total" />}
            {shown.map((g) => [
              <Row key={g.type} r={subtotal(`${g.type} pages · ${g.rows.length} · ${TYPE_NOTE[g.type]}`, g.rows)} kind="group" />,
              ...g.rows.map((r) => <Row key={r.page} r={r} kind="page" />),
            ])}
            {only === "All" && data.exceptions.map((r) => <Row key={r.page} r={r} kind="exception" />)}
          </tbody>
        </table>
        {data.pages.length === 0 && <p className="p-6 text-center text-sm text-text-secondary">No ad of this product ran to a known website page in this period.</p>}
        <p className="px-5 py-3 text-[11px] leading-relaxed text-text-tertiary">
          A page is compared once it has {rules.min_lpv.toLocaleString("en-IN")} landing page views and {rules.min_purchases} purchases, and at least{" "}
          {rules.min_coverage * 100}% of the product&apos;s spend sits on known pages. The leader is recommended when its cost per purchase is at least{" "}
          {rules.min_cpa_lead * 100}% lower than the next page and it keeps {rules.min_roas_share * 100}% of that page&apos;s ROAS.
          Each ad is counted once: under the page it currently points to, or under one of the rows marked &quot;Not compared&quot;.
          Purchases and value are Meta&apos;s, and can include items other than this product.
        </p>
      </div>
    </div>
  );
}
