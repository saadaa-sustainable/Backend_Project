import type { Rec } from "@/lib/tracker";

/** The live tracker's P&L assumptions, with its defaults. Rates are 0..1. */
export const PNL_DEFAULTS = {
  extraCancelRate: 0, exchangeRate: 0.01, exchangeCost: 200, gstRate: 0.18, logistics: 120, pgRate: 0.01,
  coinCost: 500, cogsRate: 0.28, rtoRate: 0, returnsRate: 0, minMargin: 0.15,
  adPerOrder: null as number | null, // null = follow the measured spend
};
export type Assumptions = typeof PNL_DEFAULTS;
// The key the live tracker saves under, so both pages share one set of assumptions.
export const PNL_KEY = "tracker_pnl_assumptions";
/** [key, label, is a percentage, may be negative] */
export const PNL_FIELDS: [keyof Assumptions, string, boolean, boolean?][] = [
  ["extraCancelRate", "Further cancellation", true, true],
  ["rtoRate", "RTO impact", true],
  ["returnsRate", "Incremental returns", true],
  ["exchangeRate", "Exchange rate", true],
  ["exchangeCost", "Cost / exchange", false],
  ["cogsRate", "COGS", true],
  ["gstRate", "GST on ad spend", true],
  ["pgRate", "PG fees", true],
  ["logistics", "Logistics / order", false],
  ["coinCost", "Silver coin / order", false],
  ["adPerOrder", "Ad spend / order", false],
  ["minMargin", "Target margin", true],
];

/** The live tracker's P&L arithmetic, line for line: one bucket (a day, a window or an hour) in, every figure out. */
export function computePnl(r: Rec, a: Assumptions) {
  const sales: number = r.shopify_total_sales != null ? r.shopify_total_sales : r.pnl_sales || 0;
  const orders: number = r.pnl_orders || 0;
  const units: number = r.pnl_qty || 0, coinOrders: number = r.silver_coin_orders || 0;
  const coinQty: number = r.silver_coin_qty != null ? r.silver_coin_qty : coinOrders;
  const measuredAd: number = r.spend || 0;
  const exchangeOrders: number | null = r.pnl_exchange_orders ?? null;
  // Exchange legs are not bought with ads, so they do not share the spend.
  const adOrders = Math.max(0, orders - (exchangeOrders || 0));
  const adAssumed = a.adPerOrder != null && Number.isFinite(a.adPerOrder);
  const adSpend = adAssumed ? (a.adPerOrder as number) * adOrders : measuredAd;

  const cancelledOrders: number = r.pnl_cancelled_orders || 0;
  const refunds: number = r.pnl_refunds || 0;
  const afterRefunds = sales - refunds;
  // The three allowances apply to the same figure, never to each other.
  const extraCancellation = afterRefunds * (a.extraCancelRate || 0);
  const rto = afterRefunds * (a.rtoRate || 0);
  const incReturns = afterRefunds * (a.returnsRate || 0);
  const net = afterRefunds - extraCancellation - rto - incReturns;

  const adGst = adSpend * a.gstRate;
  const logistics = orders * a.logistics;
  const pgFees = net * a.pgRate;
  const coins = coinQty * a.coinCost;
  const exchanges = orders * (a.exchangeRate || 0);
  const exchangeCost = exchanges * (a.exchangeCost || 0);
  const cogs = net * a.cogsRate;
  const totalDed = adSpend + adGst + logistics + pgFees + coins + exchangeCost + cogs;
  const cm = net - totalDed;

  const preAd = cm + adSpend + adGst;
  const preAdMargin = sales ? preAd / sales : null;
  const gst = 1 + (a.gstRate || 0);

  const g = r.shopify_gross_sales, disc = r.shopify_discounts, rev = r.shopify_returns, ns = r.ql_net_sales;
  const ship = r.shopify_shipping, rfee = r.shopify_return_fees, tax = r.shopify_taxes;
  const other = (r.shopify_duties || 0) + (r.shopify_additional_fees || 0);
  const qo = r.ql_orders_all || r.ql_orders;
  const bd = [g, disc, rev, ns, ship, rfee, tax].some((v) => v == null) ? null : {
    gross: g as number, discounts: disc as number, reversals: rev as number, netSales: ns as number,
    shipping: ship as number, returnFees: rfee as number, taxes: tax as number, other, total: sales,
    // Shown only when Shopify's own lines add up to its own total.
    ok: Math.abs(g + disc + rev - ns) < 1 && Math.abs(ns + ship + rfee + tax + other - sales) < 1,
    orders: (qo || null) as number | null,
    aov: qo ? (ns - rev) / qo : null,
    revPerOrder: qo ? -rev / qo : null,
  };

  return {
    bd, adAssumed, measuredAd, adOrders, exchangeOrders, adPerOrder: adOrders ? adSpend / adOrders : null,
    sales, orders, units, coinOrders, coinQty, adSpend,
    metaSpend: adAssumed ? null : (r.meta_spend as number | null), googleSpend: adAssumed ? null : (r.google_spend as number | null),
    kwikSpend: adAssumed ? null : (r.kwikchat_spend as number | null),
    cancelledOrders, refunds, extraCancellation, rto, incReturns, net, preAd, preAdMargin,
    roas: adSpend ? sales / adSpend : null,
    beRoas: preAd > 0 ? (sales * gst) / preAd : null,
    targetRoas: preAdMargin != null && preAdMargin > (a.minMargin || 0) ? gst / (preAdMargin - (a.minMargin || 0)) : null,
    adGst, logistics, pgFees, coins, exchanges, exchangeCost, cogs, totalDed, cm,
    asp: bd && units ? bd.netSales / units : null,
    aov: bd && orders ? bd.netSales / orders : null,
    cancelPct: orders ? cancelledOrders / orders : null,
    coinPct: orders ? coinOrders / orders : null,
    cmPct: net ? cm / net : null,
  };
}
export type Pnl = ReturnType<typeof computePnl>;

// Self-check, on the live page's own rule: realisable sales less every deduction is the margin.
if (process.env.NODE_ENV !== "production") {
  const p = computePnl({ shopify_total_sales: 1000, pnl_orders: 2, pnl_qty: 3, spend: 100, silver_coin_orders: 1 }, PNL_DEFAULTS);
  const want = 1000 - (100 + 18 + 240 + 10 + 500 + 0.02 * 200 + 280);
  console.assert(Math.abs(p.cm - want) < 1e-6 && Math.abs((p.roas ?? 0) - 10) < 1e-9, "computePnl drifted from the live tracker", p.cm, want);
}
