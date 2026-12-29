"use client";

import { useCallback, useEffect, useState } from "react";
import { RiCoinsLine, RiFundsLine, RiShoppingBasketLine, RiGroupLine } from "@remixicon/react";

import { HeroKpis, type Hero } from "@/components/tracker/hero-kpis";
import { Chip } from "@/components/base/badges/chip";
import { Checkbox } from "@/components/base/checkbox/checkbox";
import { StatusDot } from "@/components/base/badges/status-dot";
import { Meter } from "@/components/base/meter/meter";
import { SegmentedControl, SegmentedControlItem } from "@/components/base/segmented-control/segmented-control";
import { Skeleton } from "@/components/base/skeleton/skeleton";
import { Block, DataTable, Kpis, type Col } from "@/components/tracker/kit";
import { acctLabel, apiUrl, wakeFetch, useApi, winQs, type Rec, type Win } from "@/lib/tracker";
import { HourlyChartCard } from "@/components/tracker/hourly-chart-card";

/** The fields of the tracker API this page reads; the API returns many more. */
type Bucket = Rec & {
  hour_of_day?: number; sessions: number; orders: number; revenue: number; spend: number | null;
  meta_spend: number | null; google_spend: number | null; kwikchat_spend: number | null;
};
type Tracker = {
  rows: Bucket[]; compare_rows: Bucket[]; today: Bucket & { day: string; hours: number };
  compare: (Bucket & { day: string }) | null; sources: { source: string; sessions: number; share: number }[];
  latest_hour: number | null; fetched_at: string | null; first_day: string | null; last_day: string | null;
};

const inr = (v: number) => `₹${Math.round(v).toLocaleString("en-IN")}`;
const num = (v: number) => Math.round(v).toLocaleString("en-IN");
const pct = (v: number) => `${(v * 100).toFixed(2)}%`;
const x2 = (v: number) => `${v.toFixed(2)}x`;
const hh = (h: number) => `${String(h).padStart(2, "0")}:00`;
const nice = (iso: string) => new Date(iso + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short" });

const money = (v: number) => `₹${v.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const share = (v: number) => `${(v * 100).toFixed(1)}%`;
const qty = (v: number) => v.toFixed(2);
type Kind = [key: string, label: string, format: (v: number) => string, good: "up" | "down" | "none", points?: boolean];
/** The live tracker's "Efficiency and traffic mix" tiles, in its order. */
const HEROES: Kind[] = [
  ["cost_per_session", "Cost / session", money, "down"],
  ["revenue_per_session", "Rev / session", money, "up"],
  ["aov", "AOV", money, "up"],
  ["cost_per_paid_session", "Cost / paid session", money, "down"],
  ["revenue_per_paid_session", "Rev / paid session", money, "up"],
  ["amer", "AMER", x2, "up"],
  ["mer", "Blended ROAS (MER)", x2, "up"],
  ["cac", "CAC", inr, "down"],
  ["asp", "ASP", inr, "up"],
  ["qty_per_order", "Avg qty per order", qty, "up"],
  ["discount_rate", "Orders with a discount", share, "none", true],
  ["conversion_rate", "Conversion rate", pct, "up", true],
  ["atc_rate", "ATC %", pct, "up", true],
  ["conversion_rate_paid", "CR / paid", pct, "up", true],
  ["conversion_rate_direct", "CR / direct", pct, "up", true],
  ["pct_paid", "% paid sessions", share, "none", true],
  ["pct_direct", "% direct sessions", share, "none", true],
  ["ga4_arpu", "ARPU (GA4)", money, "up"],
];
/** The live tracker's hour-by-hour columns, in its order. */
const COLUMNS: Kind[] = [
  ["sessions", "Sessions", num, "up"], ["pct_paid", "% paid", share, "none", true], ["pct_direct", "% direct", share, "none", true],
  ["conversion_rate", "CR", pct, "up", true], ["atc_rate", "ATC %", pct, "up", true], ["conversion_rate_paid", "CR / paid", pct, "up", true], ["conversion_rate_direct", "CR / direct", pct, "up", true],
  ["meta_impressions", "Impressions", num, "up"], ["spend", "Spend", inr, "none"],
  ["cost_per_session", "Cost / session", money, "down"], ["cost_per_paid_session", "Cost / paid sess", money, "down"],
  ["orders", "Orders", num, "up"], ["revenue", "Total sales", inr, "up"], ["aov", "AOV", money, "up"],
  ["revenue_per_session", "Rev / session", money, "up"], ["revenue_per_paid_session", "Rev / paid sess", money, "up"],
  ["amer", "AMER", x2, "up"], ["mer", "MER", x2, "up"], ["cac", "CAC", inr, "down"], ["asp", "ASP", inr, "up"],
  ["qty_per_order", "Qty / order", qty, "up"], ["discount_rate", "% discount", share, "none", true], ["ga4_arpu", "ARPU (GA4)", money, "up"],
];
/**
 * Where each figure comes from. A figure read straight from a platform wears
 * that platform's colour; anything worked out from two or more figures is
 * black. Kwikchat has no colour of its own and is treated as calculated.
 */
type Source = "shopify" | "meta" | "google";
const SOURCE: Record<string, Source> = {
  sessions: "shopify", orders: "shopify", revenue: "shopify",
  new_customer_revenue: "shopify", returning_customer_revenue: "shopify",
  meta_impressions: "meta", meta_spend: "meta",
  google_spend: "google", ga4_arpu: "google", // GA4 is Google's own figure
};
const TONE: Record<Source, string> = { shopify: "text-green-700", meta: "text-blue-600", google: "text-yellow-600" };
const tone = (key: string) => (SOURCE[key] ? TONE[SOURCE[key]] : "text-text-primary");
const LEGEND: [string, string][] = [["Shopify", "bg-green-700"], ["Meta", "bg-blue-600"], ["Google", "bg-yellow-600"], ["Calculated", "bg-text-primary"]];

/** Rates change in percentage points, everything else in per cent. */
function change(now: number | null | undefined, then: number | null | undefined, good: Kind[3], points?: boolean) {
  if (now == null || then == null || (!points && !then)) return undefined;
  const v = points ? (now - then) * 100 : ((now - then) / then) * 100;
  // Colour follows the sign: a rise is green and a fall is red, whatever the metric.
  void good;
  const tone = Math.abs(v) < 0.005 ? null : v > 0;
  return { text: `${v > 0 ? "+" : ""}${v.toFixed(points ? 2 : 1)}${points ? " pp" : "%"}`, color: tone === null ? "neutral" as const : tone ? "lime" as const : "rose" as const };
}

const METRICS = {
  revenue: { label: "Sales", format: inr, icon: RiCoinsLine },
  orders: { label: "Orders", format: num, icon: RiShoppingBasketLine },
  sessions: { label: "Sessions", format: num, icon: RiGroupLine },
  spend: { label: "Spend", format: inr, icon: RiFundsLine },
} as const;
type MetricKey = keyof typeof METRICS;

/** The change against the comparison, and whether it is good news. */
function delta(now: number | null, then: number | null | undefined, goodWhen: "up" | "down" | "none" = "up"): { delta: string; deltaColor: "lime" | "rose" | "neutral" } {
  if (now === null || !then) return { delta: "no comparison", deltaColor: "neutral" };
  const change = ((now - then) / then) * 100;
  void goodWhen;
  const good = Math.abs(change) < 0.05 ? null : change > 0;
  return { delta: `${change > 0 ? "+" : ""}${change.toFixed(1)}%`, deltaColor: good === null ? "neutral" : good ? "lime" : "rose" };
}

export function HourlySection(w: Win) {
  const { day, tick } = w;
  const query = winQs(w, { range: true, cmp: true });
  const [data, setData] = useState<Tracker | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [metric, setMetric] = useState<MetricKey>("revenue");
  const [showChange, setShowChange] = useState(true);
  const aud = useApi(day ?? data?.today?.day ? `tracker/audience?day=${day ?? data?.today?.day}` : null, tick).data;

  const load = useCallback(() => {
    wakeFetch(apiUrl(`hourly-tracker${query}`))
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`The tracker API answered ${r.status}`))))
      .then((d: Tracker) => { setData(d); setError(null); })
      .catch((e: Error) => setError(e.message));
  }, [query, tick]);
  useEffect(load, [load]);

  if (error && !data) return <p className="text-body-regular text-text-error-primary">Could not load the tracker: {error}.</p>;

  const t = data?.today, c = data?.compare ?? null;
  const rows = data?.rows ?? [];
  const cmpByHour = new Map((data?.compare_rows ?? []).map((r) => [r.hour_of_day, r]));
  const labels = rows.map((r) => hh(r.hour_of_day ?? 0));
  const series = (pick: (r: Bucket) => number | null) => rows.map((r) => pick(r) ?? 0);
  const cmpLabel = c ? nice(c.day) : null;

  // The four a day is judged on. Each opens its own chart when pointed at.
  const hero = (key: string, label: string, format: (v: number) => string, about: string, goodWhen: "up" | "down" | "none" = "up"): Hero => {
    const d = t ? delta(t[key] ?? null, c?.[key], goodWhen) : null;
    return {
      key, label, format, about, tone: tone(key), value: t?.[key] == null ? "—" : format(t[key]),
      delta: d && c ? { text: d.delta as string, color: d.deltaColor as "lime" | "rose" | "neutral" } : undefined,
      points: Array.from({ length: 24 }, (_, h) => ({ label: hh(h), now: rows.find((r) => r.hour_of_day === h)?.[key] ?? null, then: cmpByHour.get(h)?.[key] ?? null })),
    };
  };
  const heroes: Hero[] = [
    hero("revenue", "Total sales", inr, "Shopify's Total sales for each hour: gross sales less discounts and reversals, plus shipping and taxes."),
    hero("sessions", "Sessions", num, "Storefront sessions that started in each hour, from every source."),
    hero("spend", "Spend", inr, "Meta, Google and Kwikchat ad spend in each hour. Google and Kwikchat are day totals shared across the hours.", "none"),
    hero("conversion_rate", "Conversion rate", pct, "Orders divided by sessions, hour by hour."),
    // Each one's share of the two together, so the pair reads as a 100% split.
    ...(["new_customer_revenue", "returning_customer_revenue"] as const).map((k) => {
      const both = (t?.new_customer_revenue ?? 0) + (t?.returning_customer_revenue ?? 0);
      const h = k === "new_customer_revenue"
        ? hero(k, "New customer sales", inr, "Shopify's sales to first-time customers in each hour.")
        : hero(k, "Returning customer sales", inr, "Shopify's sales to customers who had ordered before, in each hour.");
      return { ...h, note: both > 0 && t?.[k] != null ? `${((t[k] / both) * 100).toFixed(1)}% of new + returning` : undefined };
    }),
  ];
  const audSegs = Object.entries((aud?.today ?? {}) as Record<string, Rec>);
  // Largest account first, by today's spend across the audience types.
  const acctSpend = (a: Rec) => Object.values((a.today ?? {}) as Record<string, Rec>).reduce((s, c) => s + (c.spend ?? 0), 0);
  const audAccounts = Object.entries((aud?.accounts ?? {}) as Record<string, Rec>).sort((a, b) => acctSpend(b[1]) - acctSpend(a[1]));
  const audTotal = audSegs.reduce((n, [, o]) => n + (o.spend || 0), 0);
  // Funnel and share of sale. The channel figures exist per hour only, so they are added up here;
  // the comparison takes the same hours of its day, as the tiles above do.
  const hoursIn = new Set(rows.map((r) => r.hour_of_day));
  const cmpRows = (data?.compare_rows ?? []).filter((r) => hoursIn.has(r.hour_of_day));
  // One row per utm_source; the ingest has already folded Meta's and Google's spellings into one each.
  type ByChannel = Record<string, number> | null | undefined;
  const channelsOf = (list: Bucket[]) => {
    const out: Record<string, { sessions: number; orders: number; sales: number }> = {};
    const put = (m: ByChannel, f: "sessions" | "orders" | "sales") => {
      for (const [k, v] of Object.entries(m ?? {})) (out[k] ??= { sessions: 0, orders: 0, sales: 0 })[f] += v ?? 0;
    };
    for (const r of list as (Bucket & { sessions_by_channel?: ByChannel; orders_by_channel?: ByChannel; revenue_by_channel?: ByChannel })[]) {
      put(r.sessions_by_channel, "sessions"); put(r.orders_by_channel, "orders"); put(r.revenue_by_channel, "sales");
    }
    return out;
  };
  const TOP_CHANNELS = 6;
  const byNow = channelsOf(rows), byThen = c ? channelsOf(cmpRows) : null;
  const total = (m: Record<string, { sales: number }>) => Object.values(m).reduce((n, x) => n + x.sales, 0);
  const chSales = total(byNow), chSalesThen = byThen ? total(byThen) : 0;
  const ranked = Object.entries(byNow).sort((x, y) => y[1].sales - x[1].sales || y[1].sessions - x[1].sessions);
  const tail = ranked.slice(TOP_CHANNELS);
  const sumOf = (names: string[], m: typeof byNow) => names.reduce((n, k) => ({
    sessions: n.sessions + (m[k]?.sessions ?? 0), orders: n.orders + (m[k]?.orders ?? 0), sales: n.sales + (m[k]?.sales ?? 0) }), { sessions: 0, orders: 0, sales: 0 });
  // The tail's comparison is the same sources on the other day, not that day's own tail.
  const chNow = [
    ...ranked.slice(0, TOP_CHANNELS).map(([name, x]) => ({ name, ...x, then: byThen?.[name]?.sales ?? 0 })),
    ...(tail.length ? [{ name: `${tail.length} other sources`, ...sumOf(tail.map(([k]) => k), byNow), then: byThen ? sumOf(tail.map(([k]) => k), byThen).sales : 0 }] : []),
  ];
  const share = (v: number, of: number) => (of > 0 ? v / of : null);
  const ratio = (x: number | null | undefined, of: number | null | undefined) => (x != null && of ? x / of : null);
  const pct2 = (v: number | null) => (v == null ? "—" : `${(v * 100).toFixed(2)}%`);
  const funnel: [label: string, key: string, rate: string | null, from: string | null][] = [
    ["Sessions", "sessions", null, null], ["Added to cart", "sessions_with_cart", "of sessions", "sessions"], ["Orders", "orders", "of carts", "sessions_with_cart"],
  ];
  const custSales = (t?.new_customer_revenue ?? 0) + (t?.returning_customer_revenue ?? 0);
  const custSalesThen = (c?.new_customer_revenue ?? 0) + (c?.returning_customer_revenue ?? 0);
  // One card per ad account: its audience types added together. Spend comes from the hourly
  // rows, so it has the comparison day's same hours to be measured against.
  const sumSpan = (span: Record<string, Rec> | undefined) => Object.values(span ?? {}).reduce(
    (n: Rec, o) => ({ spend: n.spend + (o.spend || 0), value: n.value + (o.value || 0), impr: n.impr + (o.impr || 0), reach: n.reach + (o.reach || 0) }),
    { spend: 0, value: 0, impr: 0, reach: 0 });
  const metaNow = (t?.meta_spend_by_account ?? {}) as Record<string, number>, metaThen = (c?.meta_spend_by_account ?? {}) as Record<string, number>;
  const metaNowTotal = Object.values(metaNow).reduce((n, v) => n + v, 0);
  const columns: Col[] = [
    { h: "Hour", cell: (r) => <>{hh(r.hour_of_day)}{r.hour_of_day === data?.latest_hour && <Chip variant="subtle" color="blue" className="ms-2">live</Chip>}</> },
    ...COLUMNS.map(([k, label, format, good, points]): Col => ({ h: label, cell: (r) => {
      const was = cmpByHour.get(r.hour_of_day)?.[k], d = change(r[k], was, good, points);
      // Stacked as on the live page: the day, the comparison under it in grey, then the change.
      return (
        <span className="flex flex-col items-end whitespace-nowrap">
          <span className={tone(k)}>{r[k] == null ? "—" : format(r[k])}</span>
          {c && <span className="text-caption-1-medium text-text-tertiary">{was == null ? "—" : format(was)}</span>}
          {c && showChange && d && <span className={d.color === "lime" ? "text-caption-1-medium text-state-success-text" : d.color === "rose" ? "text-caption-1-medium text-text-error-primary" : "text-caption-1-medium text-text-tertiary"}>{d.text}</span>}
        </span>
      );
    } })),
  ];

  // All 24 hours on the axis, so the comparison day's evening is visible ahead of now.
  const chart = Array.from({ length: 24 }, (_, h) => {
    const now = rows.find((r) => r.hour_of_day === h), then = cmpByHour.get(h);
    return { label: hh(h), current: now ? (now[metric] ?? 0) : null, previous: then ? (then[metric] ?? 0) : null };
  });
  // Meta by ad account where the hours carry it (largest first); one Meta line for older days.
  const metaAccounts = Object.entries((t?.meta_spend_by_account ?? {}) as Record<string, number>).filter(([, v]) => v > 0).sort((a, b) => b[1] - a[1]);
  const spendParts: [name: string, spend: number | null, source: "meta" | "google" | "kwikchat"][] = !t ? [] : [
    ...(metaAccounts.length ? metaAccounts.map(([name, v]): [string, number, "meta"] => [`Meta · ${acctLabel(name)}`, v, "meta"]) : [["Meta", t.meta_spend, "meta"] as [string, number | null, "meta"]]),
    ["Google", t.google_spend, "google"], ["Kwikchat", t.kwikchat_spend, "kwikchat"],
  ];

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="flex items-center gap-2 text-body-regular text-text-secondary">
          <StatusDot color="green" />
          {t ? `${nice(t.day)} · ${t.hours} hours in · latest hour ${hh(data?.latest_hour ?? 0)} IST` : "Loading the day…"}
        </p>
        <p className="flex flex-wrap items-center gap-x-4 gap-y-1 text-body-2-medium text-text-secondary" aria-label="Figure colours by source">
          {LEGEND.map(([name, dot]) => <span key={name} className="flex items-center gap-1.5"><span className={`size-2 rounded-full ${dot}`} />{name}</span>)}
        </p>
      </div>

      <Skeleton isLoaded={!!t} className="min-h-[150px] rounded-2xl">
        <HeroKpis heroes={heroes} compareLabel={cmpLabel}
                  period={t ? `${nice(t.day)} · ${t.hours} hours in${cmpLabel ? ` · against ${cmpLabel}` : ""}` : ""} />
      </Skeleton>
      {t && (
        <Block title="Efficiency and traffic mix" note={cmpLabel ? `Under each figure: ${cmpLabel}, same hours` : undefined}>
          <Kpis items={HEROES.map(([k, label, format, good, points]) => ({
            label, tone: tone(k), value: t[k] == null ? "—" : format(t[k]), delta: change(t[k], c?.[k], good, points),
            note: c ? (c[k] == null ? "—" : format(c[k])) : undefined,
          }))} />
        </Block>
      )}
      {t && t.sessions != null && (
        <Block title="Funnel and share of sale" note={`Sessions to orders, and where the sales came from${cmpLabel ? ` · against ${cmpLabel}, same hours` : ""}`}>
          <div className="grid gap-4 lg:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]">
            {/* The taper is the funnel's shape, not a scale: each stage says how much of the one above it kept going. */}
            <div className="flex min-w-0 flex-col justify-center gap-1 rounded-2xl border border-border-table p-4" role="img"
                 aria-label={funnel.map(([label, k]) => `${label} ${num(t[k])}`).join(", ")}>
              {funnel.map(([label, k, rate, from], i) => {
                const d = change(t[k], c?.[k], "up"), step = from ? ratio(t[k], t[from]) : null, stepThen = from ? ratio(c?.[k], c?.[from]) : null;
                const dStep = change(step, stepThen, "up", true);
                // Each stage starts as wide as the one above it ended, so the sides run in one line.
                const top = 100 - i * 24, inset = (12 / top) * 100;
                return (
                  <div key={k} className="grid grid-cols-[minmax(0,3fr)_minmax(0,2fr)] items-center gap-x-4 gap-y-1">
                    {rate && (
                      <p className="col-span-2 grid grid-cols-subgrid items-center text-body-2-medium tabular-nums text-text-secondary">
                        <span className="text-center">↓ {step == null ? "—" : pct(step)} {rate}</span>
                        <span>{dStep && <Chip variant="subtle" color={dStep.color}>{dStep.text}</Chip>}</span>
                      </p>
                    )}
                    <div className={`mx-auto flex h-14 flex-col items-center justify-center text-white ${["bg-blue-700", "bg-blue-600", "bg-blue-500"][i]}`}
                         style={{ width: `${top}%`, clipPath: `polygon(0 0, 100% 0, ${100 - inset}% 100%, ${inset}% 100%)` }}>
                      <span className="text-caption-1-medium">{label}</span>
                      <span className="text-headline-medium tabular-nums">{t[k] == null ? "—" : num(t[k])}</span>
                    </div>
                    <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-caption-1-medium tabular-nums text-text-tertiary">
                      {d && <Chip variant="subtle" color={d.color}>{d.text}</Chip>}
                      {c && <span>{c[k] == null ? "—" : num(c[k])} on {cmpLabel}</span>}
                    </p>
                  </div>
                );
              })}
              <p className="mt-2 text-center text-body-2-medium tabular-nums text-text-secondary">
                Sessions to orders {pct2(ratio(t.orders, t.sessions))} · Total sales <span className={TONE.shopify}>{inr(t.revenue)}</span>
              </p>
            </div>
            <div className="flex min-w-0 flex-col gap-3 rounded-2xl border border-border-table p-4">
              <div className="overflow-x-auto"><table className="w-full whitespace-nowrap text-body-2-medium tabular-nums text-text-secondary">
                <thead><tr className="text-text-tertiary">
                  {["utm_source", "Sessions", "Orders", "Conversion", "Sales", "Share of sale", ""].map((h, i) => <th key={i} className={`pb-1.5 font-normal ${i ? "ps-4 text-end" : "text-start"}`}>{h}</th>)}
                </tr></thead>
                <tbody>
                  {chNow.map((x) => {
                    const sh = share(x.sales, chSales), shThen = byThen && chSalesThen ? share(x.then, chSalesThen) : null, d = change(sh, shThen, "up", true);
                    return (
                      <tr key={x.name} className="border-t border-separator-border">
                        <td className="py-1.5 text-start text-text-primary">{x.name}</td>
                        <td className="ps-4 text-end">{num(x.sessions)}</td>
                        <td className="ps-4 text-end">{num(x.orders)}</td>
                        <td className="ps-4 text-end">{pct2(ratio(x.orders, x.sessions))}</td>
                        <td className="ps-4 text-end">{inr(x.sales)}</td>
                        <td className="ps-4 text-end">{sh == null ? "—" : pct(sh)}</td>
                        <td className="w-px ps-2 text-end">{d && <Chip variant="subtle" color={d.color}>{d.text}</Chip>}</td>
                      </tr>
                    );
                  })}
                  {!chNow.length && <tr className="border-t border-separator-border"><td colSpan={7} className="py-1.5 text-start text-text-tertiary">No breakdown by source is stored for these hours yet.</td></tr>}
                  <tr className="border-t border-separator-border text-text-primary">
                    <td className="py-1.5 text-start">Attributed sales</td><td /><td /><td /><td className="ps-4 text-end">{inr(chSales)}</td><td className="ps-4 text-end">100%</td><td />
                  </tr>
                  {custSales > 0 && ([["New customers", t.new_customer_revenue, c?.new_customer_revenue], ["Returning customers", t.returning_customer_revenue, c?.returning_customer_revenue]] as [string, number | null, number | null | undefined][]).map(([label, v, was], i) => {
                    const sh = share(v ?? 0, custSales), d = change(sh, c && custSalesThen ? share(was ?? 0, custSalesThen) : null, "up", true);
                    return (
                      <tr key={label} className={i ? "border-t border-separator-border" : "border-t-4 border-separator-border"}>
                        <td className="py-1.5 text-start text-text-primary">{label}</td>
                        <td colSpan={3} className="ps-4">
                          <div className="h-1.5 overflow-hidden rounded-full bg-background-secondary-default" aria-hidden>
                            <div className="h-full rounded-full bg-green-700" style={{ width: `${(sh ?? 0) * 100}%` }} />
                          </div>
                        </td>
                        <td className="ps-4 text-end">{v == null ? "—" : inr(v)}</td>
                        <td className="ps-4 text-end">{sh == null ? "—" : pct(sh)}</td>
                        <td className="w-px ps-2 text-end">{d && <Chip variant="subtle" color={d.color}>{d.text}</Chip>}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table></div>
              <p className="mt-auto text-caption-1-medium text-text-tertiary">Each order counts under its last-click utm_source, so sales add up to attributed sales, not to Total sales. meta and google include every spelling of each (facebook, ig, yt_ads and the like).</p>
            </div>
          </div>
        </Block>
      )}
      {audTotal > 0 && (
        <Block title="Meta spend by audience type" note={`Day to date · ROAS as Meta reports it · refreshed hourly${(aud?.other ?? 0) >= 1 ? ` · ${inr(aud?.other)} more is in no audience type` : ""}`}>
          <div className="grid gap-px overflow-hidden rounded-2xl border border-border-table bg-separator-border md:grid-cols-3">
            {audSegs.map(([name, o]) => {
              const w = (aud?.d7?.[name] ?? {}) as Rec, roas = o.spend ? o.value / o.spend : null, r7 = w.spend ? w.value / w.spend : null;
              const p = (aud?.p7?.[name] ?? {}) as Rec, rp7 = p.spend ? p.value / p.spend : null;
              const d = change(roas, r7, "up"), d7 = change(r7, rp7, "up");
              return (
                <section key={name} className="flex flex-col gap-1 bg-background-full p-4">
                  <p className="text-body-medium text-text-secondary">{name}</p>
                  <p className="flex flex-wrap items-center gap-2">
                    <span className={`text-title-2-medium tabular-nums ${TONE.meta}`}>{inr(o.spend)}</span>
                    <Chip variant="subtle" color="neutral">{Math.round((o.spend / audTotal) * 100)}% of Meta</Chip>
                  </p>
                  {([["ROAS (Meta-reported)", <>{roas == null ? "—" : x2(roas)} {d && <Chip variant="subtle" color={d.color}>{d.text}</Chip>}</>],
                     ["7-day ROAS", <>{r7 == null ? "—" : x2(r7)} {d7 && <Chip variant="subtle" color={d7.color}>{d7.text}</Chip>}</>],
                     ["7 days earlier", rp7 == null ? "—" : x2(rp7)],
                     ["Frequency", o.reach ? (o.impr / o.reach).toFixed(2) : "—"]] as [string, React.ReactNode][]).map(([k, v]) => (
                    <p key={k} className="flex items-center justify-between gap-3 text-body-2-medium text-text-tertiary tabular-nums">
                      <span>{k}</span><span className="flex items-center gap-2 text-text-secondary">{v}</span>
                    </p>
                  ))}
                  {audAccounts.length > 1 && (
                    <table className="mt-2 w-full border-t border-separator-border text-body-2-medium tabular-nums text-text-secondary">
                      <thead><tr className="text-text-tertiary">
                        {["By account", "Spend", "ROAS", "7-day"].map((h, i) => <th key={h} className={`pt-2 font-normal ${i ? "text-right" : "text-left"}`}>{h}</th>)}
                      </tr></thead>
                      <tbody>{audAccounts.map(([acct, a]) => {
                        const t = (a.today?.[name] ?? {}) as Rec, w7 = (a.d7?.[name] ?? {}) as Rec;
                        return (
                          <tr key={acct}>
                            <td className="pr-2 text-left text-text-tertiary" title={acct}>{acctLabel(acct)}</td>
                            <td className="text-right">{inr(t.spend ?? 0)} · {o.spend ? Math.round(((t.spend ?? 0) / o.spend) * 100) : 0}%</td>
                            <td className="pl-3 text-right">{t.spend ? x2(t.value / t.spend) : "—"}</td>
                            <td className="pl-3 text-right">{w7.spend ? x2(w7.value / w7.spend) : "—"}</td>
                          </tr>
                        );
                      })}</tbody>
                    </table>
                  )}
                </section>
              );
            })}
          </div>
        </Block>
      )}
      {audAccounts.length > 1 && metaNowTotal > 0 && (
        <Block title="Meta spend by account" note={`Day to date${cmpLabel ? ` · spend against ${cmpLabel}, same hours` : ""} · ROAS as Meta reports it`}>
          <div className="grid gap-px overflow-hidden rounded-2xl border border-border-table bg-separator-border md:grid-cols-2">
            {audAccounts.map(([acct, a]) => {
              const o = sumSpan(a.today), w = sumSpan(a.d7), p = sumSpan(a.p7);
              const spend = metaNow[acct] ?? o.spend, was = metaThen[acct];
              const roas = o.spend ? o.value / o.spend : null, r7 = w.spend ? w.value / w.spend : null, rp7 = p.spend ? p.value / p.spend : null;
              const ds = change(spend, was, "none"), d = change(roas, r7, "up"), d7 = change(r7, rp7, "up");
              return (
                <section key={acct} className="flex flex-col gap-1 bg-background-full p-4">
                  <p className="text-body-medium text-text-secondary" title={acct}>{acctLabel(acct)}</p>
                  <p className="flex flex-wrap items-center gap-2">
                    <span className={`text-title-2-medium tabular-nums ${TONE.meta}`}>{inr(spend)}</span>
                    {ds && <Chip variant="subtle" color={ds.color}>{ds.text}</Chip>}
                    <Chip variant="subtle" color="neutral">{Math.round((spend / metaNowTotal) * 100)}% of Meta</Chip>
                  </p>
                  {([[cmpLabel ? `Spend on ${cmpLabel}, same hours` : "Spend on the comparison day", was == null ? "—" : inr(was)],
                     ["ROAS (Meta-reported)", <>{roas == null ? "—" : x2(roas)} {d && <Chip variant="subtle" color={d.color}>{d.text}</Chip>}</>],
                     ["7-day ROAS", <>{r7 == null ? "—" : x2(r7)} {d7 && <Chip variant="subtle" color={d7.color}>{d7.text}</Chip>}</>],
                     ["7 days earlier", rp7 == null ? "—" : x2(rp7)]] as [string, React.ReactNode][]).map(([k, v]) => (
                    <p key={k} className="flex items-center justify-between gap-3 text-body-2-medium text-text-tertiary tabular-nums">
                      <span>{k}</span><span className="flex items-center gap-2 text-text-secondary">{v}</span>
                    </p>
                  ))}
                </section>
              );
            })}
          </div>
        </Block>
      )}

      <div className="grid gap-4 lg:grid-cols-3">
        <HourlyChartCard
          className="lg:col-span-2"
          title={METRICS[metric].label}
          tone={tone(metric)}
          data={chart}
          format={METRICS[metric].format}
          compareLabel={cmpLabel}
          controls={
            <SegmentedControl aria-label="Metric" selectedKeys={new Set([metric])}
                              onSelectionChange={(keys) => { const k = [...keys][0]; if (k) setMetric(k as MetricKey); }}>
              {(Object.keys(METRICS) as MetricKey[]).map((k) => (
                <SegmentedControlItem key={k} id={k}>{METRICS[k].label}</SegmentedControlItem>
              ))}
            </SegmentedControl>
          }
        />
        <section className="flex min-w-0 flex-col gap-5 rounded-2xl bg-background-secondary-default p-4">
          <div className="flex flex-col gap-3">
            <p className="text-body-medium text-text-secondary">Where the spend went</p>
            {spendParts.map(([name, v, source]) => (
              <Meter key={name} label={name} size="sm" value={t?.spend ? ((v ?? 0) / t.spend) * 100 : 0}
                     tone={source === "google" ? "warning" : "accent"}
                     valueLabel={<><span className={tone(`${source}_spend`)}>{inr(v ?? 0)}</span> · {t?.spend ? (((v ?? 0) / t.spend) * 100).toFixed(0) : 0}%</>} />
            ))}
          </div>
          <div className="flex flex-col gap-3">
            <p className="text-body-medium text-text-secondary">Where the sessions came from</p>
            {(data?.sources ?? []).slice(0, 5).map((s) => (
              <Meter key={s.source} label={s.source} size="sm" value={s.share * 100} tone="success"
                     valueLabel={<><span className={TONE.shopify}>{num(s.sessions)}</span> · {(s.share * 100).toFixed(1)}%</>} />
            ))}
          </div>
        </section>
      </div>

      <Block title="Hour by hour" note={cmpLabel ? `Each cell: the day, then ${cmpLabel} in grey` : undefined}
             aside={c ? <Checkbox isSelected={showChange} onChange={setShowChange}>% change</Checkbox> : undefined}>
        <DataTable label="The day hour by hour, newest first" rows={[...rows].reverse()} cols={columns} />
      </Block>
    </div>
  );
}
