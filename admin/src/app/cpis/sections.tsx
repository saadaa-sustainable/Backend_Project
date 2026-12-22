"use client";

import { useEffect, useMemo, useState } from "react";
import { ExportButton } from "@/components/ExportButton";
import { fetchCpisUntaggedAds, fetchCpisUtm, type CpisUntaggedAd, type CpisUtmWindow } from "@/lib/api";
import { CpisLandingPages } from "../user/analytics/CpisLandingPages";
import { Segmented } from "../user/analytics/SectionChrome";

const inr = (v: number) => `₹${Math.round(v).toLocaleString("en-IN")}`;
/** A landing URL as its path on the site, without the tracking query. */
const pathOf = (url: string) => url.replace(/^https?:\/\/[^/]+/, "").split("?")[0] || "/";

/** Landing pages as a section: pick a product, read its pages and the page to prefer. */
export function LandingSection() {
  const [products, setProducts] = useState<{ sku: string; name: string | null }[] | null>(null);
  const [error, setError] = useState(false);
  const [q, setQ] = useState("");
  const [sku, setSku] = useState<string | null>(null);
  useEffect(() => {
    // Same list and order as the Products table: highest ad spend first.
    fetchCpisUtm({ window: "30d", limit: 250 })
      .then((r) => { const p = r.rows.map((x) => ({ sku: x.master_sku, name: x.product_name })); setProducts(p); setSku((s) => s ?? p[0]?.sku ?? null); })
      .catch(() => setError(true));
  }, []);
  const shown = useMemo(() => {
    const k = q.trim().toLowerCase();
    return (products ?? []).filter((p) => !k || p.sku.toLowerCase().includes(k) || (p.name ?? "").toLowerCase().includes(k));
  }, [products, q]);
  if (error) return <p className="p-6 text-sm text-text-secondary">Could not load the products.</p>;
  if (!products) return <p className="p-6 text-sm text-text-secondary">Loading products…</p>;
  const current = products.find((p) => p.sku === sku);
  return (
    <div className="dam-split">
      <div className="dam-picker border border-border-primary bg-bg-white">
        <input type="search" aria-label="Find a product" placeholder="Find a product" value={q} onChange={(e) => setQ(e.target.value)}
               className="m-2 border border-border-primary bg-bg-white px-3 py-2 text-[13px]" />
        <ul aria-label="Products">
          {shown.map((p) => (
            <li key={p.sku}>
              <button type="button" aria-current={p.sku === sku ? "true" : undefined} onClick={() => setSku(p.sku)}>
                <b className="font-mono">{p.sku}</b><span>{p.name ?? ""}</span>
              </button>
            </li>
          ))}
          {shown.length === 0 && <li className="px-3 py-2 text-[12px] text-text-secondary">No product matches.</li>}
        </ul>
      </div>
      <div className="dam-detail border border-border-primary bg-bg-white">
        {current && (
          <>
            <div className="flex items-baseline gap-3 border-b border-border-primary px-5 py-3">
              <span className="font-mono text-[18px] font-bold">{current.sku}</span>
              <span className="truncate text-sm text-text-secondary">{current.name}</span>
            </div>
            <CpisLandingPages key={current.sku} masterSku={current.sku} />
          </>
        )}
      </div>
    </div>
  );
}

const WINDOWS = [{ value: "7d", label: "7 days" }, { value: "30d", label: "30 days" }, { value: "90d", label: "90 days" }];

/** Untagged ads as a section: the spending ads with no product, to tag or rename. */
export function UntaggedSection() {
  const [win, setWin] = useState<CpisUtmWindow>("30d");
  const [res, setRes] = useState<{ win: string; from: string; to: string; ads: CpisUntaggedAd[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [q, setQ] = useState("");
  useEffect(() => {
    let live = true;
    fetchCpisUntaggedAds({ window: win, limit: 5000 }) // the endpoint's ceiling, so the totals cover every ad
      .then((r) => { if (live) { setError(null); setRes({ win, from: r.window_from, to: r.window_to, ads: r.ads }); } })
      .catch(() => live && setError(win));
    return () => { live = false; };
  }, [win]);
  const loaded = res?.win === win ? res : null;
  const ads = useMemo(() => {
    const k = q.trim().toLowerCase();
    return (loaded?.ads ?? []).filter((a) => !k || [a.ad_name, a.ad_id, a.account_name, a.reason, a.landing_page_url].some((v) => (v ?? "").toLowerCase().includes(k)));
  }, [loaded, q]);
  const spend = ads.reduce((s, a) => s + a.spend, 0);
  const noLink = ads.filter((a) => !a.landing_page_url).length;
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-3 border border-border-primary bg-bg-white px-4 py-3">
        <Segmented options={WINDOWS} value={win} onChange={(v) => setWin(v as CpisUtmWindow)} />
        <input type="search" aria-label="Find an ad" placeholder="Find an ad, account or page" value={q} onChange={(e) => setQ(e.target.value)}
               className="min-w-[240px] flex-1 border border-border-primary bg-bg-white px-3 py-2 text-[13px]" />
        <ExportButton rows={ads} filename="cpis_untagged_ads" />
      </div>
      {error === win && <p className="p-6 text-sm text-text-secondary">Could not load the untagged ads.</p>}
      {error !== win && !loaded && <p className="p-6 text-sm text-text-secondary">Loading untagged ads…</p>}
      {loaded && (
        <>
          <div className="grid grid-cols-2 gap-[10px] md:grid-cols-4">
            {[["Untagged ads", ads.length.toLocaleString("en-IN")], ["Their spend", inr(spend)],
              ["With no landing page", noLink.toLocaleString("en-IN")], ["Period", `${loaded.from} → ${loaded.to}`]].map(([label, value]) => (
              <div key={label} className="border border-border-primary bg-bg-white px-4 py-3">
                <div className="text-[11px] text-text-secondary">{label}</div>
                <div className="mt-1 font-mono text-[18px] font-semibold">{value}</div>
              </div>
            ))}
          </div>
          <p className="text-[12px] text-text-secondary">
            Until an ad is tagged, its spend is placed by its landing page. To tag one, put the product code in the ad&apos;s name or set a tag by hand.
            {loaded.ads.length >= 5000 && " Showing the 5,000 highest-spending ads."}
          </p>
          <div className="overflow-auto border border-border-primary" style={{ maxHeight: "calc(100vh - 16px)" }}>
            <table className="w-full text-left">
              <thead>
                <tr>
                  {["Ad name", "Account", "Why it has no product", "Landing page"].map((h) => <th key={h} className="sticky top-0 px-3 py-2">{h}</th>)}
                  <th className="sticky top-0 px-3 py-2 text-right">Spend</th>
                </tr>
              </thead>
              <tbody>
                {ads.map((a) => (
                  <tr key={a.ad_id}>
                    <td className="max-w-[460px] break-all px-3 py-2.5" title={a.ad_id}>{a.ad_name ?? a.ad_id}</td>
                    <td className="whitespace-nowrap px-3 py-2.5 text-text-secondary">{a.account_name ?? "—"}</td>
                    <td className="px-3 py-2.5 text-text-secondary">{a.reason ?? "—"}</td>
                    <td className="max-w-[320px] break-all px-3 py-2.5">
                      {a.landing_page_url
                        ? <a href={a.landing_page_url} target="_blank" rel="noreferrer" className="underline decoration-dotted underline-offset-2">{pathOf(a.landing_page_url)}</a>
                        : <span className="text-text-tertiary">No link</span>}
                    </td>
                    <td className="whitespace-nowrap px-3 py-2.5 text-right font-mono tabular-nums">{inr(a.spend)}</td>
                  </tr>
                ))}
                {ads.length === 0 && <tr><td colSpan={5} className="px-3 py-6 text-center text-text-secondary">{q ? "No ad matches." : "Every spending ad has a product."}</td></tr>}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
}
