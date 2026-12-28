"use client";

import { useState } from "react";
import { Chip } from "@/components/base/badges/chip";
import { Meter } from "@/components/base/meter/meter";
import { SegmentedControl, SegmentedControlItem } from "@/components/base/segmented-control/segmented-control";
import { Block, DataTable, Kpis, Loaded, chipFor } from "@/components/tracker/kit";
import { delta, hh, inr, nice, num, pct, ratio, useApi, winQs, x2, type Rec, type Win } from "@/lib/tracker";

type P = Win;

function Pick<T extends string>({ label, value, onChange, options }: { label: string; value: T; onChange: (v: T) => void; options: [T, string][] }) {
  return (
    <SegmentedControl aria-label={label} selectedKeys={new Set([value])}
                      onSelectionChange={(keys) => { const k = [...keys][0]; if (k) onChange(k as T); }}>
      {options.map(([k, l]) => <SegmentedControlItem key={k} id={k}>{l}</SegmentedControlItem>)}
    </SegmentedControl>
  );
}

/* -------------------------------------------------------------- Quantity */

export function QuantitySection(w: P) {
  const s = useApi(`quantity${winQs(w, { range: true, cmp: true })}`, w.tick);
  const d = s.data, c = (d?.compare ?? {}) as Rec;
  const mix = Object.entries((d?.mix ?? {}) as Record<string, number>);
  const cMix = (c.mix ?? {}) as Record<string, number>, hasCmp = !!d?.compare;
  const cHour = new Map(((d?.compare_hours ?? []) as Rec[]).map((r) => [r.hour, r]));
  // Stacked as on the hourly tracker: the figure, the comparison under it in grey, then the change.
  const versus = (r: Rec, k: string, format: (v: number) => string) => {
    const was = cHour.get(r.hour)?.[k], ch = delta(r[k], was);
    return (
      <span className="flex flex-col items-end whitespace-nowrap">
        <span>{r[k] == null ? "—" : format(r[k])}</span>
        {hasCmp && <span className="text-caption-1-medium text-text-tertiary">{was == null ? "—" : format(was)}</span>}
        {hasCmp && ch && <span className={`text-caption-1-medium ${ch.color === "lime" ? "text-state-success-text" : ch.color === "rose" ? "text-text-error-primary" : "text-text-tertiary"}`}>{ch.text}</span>}
      </span>
    );
  };
  return (
    <Loaded state={s}>
      {d && <>
        <Kpis items={[
          { label: "Units", value: num(d.qty), delta: delta(d.qty, c.qty) },
          { label: "Orders", value: num(d.orders), delta: delta(d.orders, c.orders) },
          { label: "Units per order", value: Number(d.qty_per_order).toFixed(2), delta: delta(d.qty_per_order, c.qty_per_order) },
          { label: "AOV", value: inr(d.aov), delta: delta(d.aov, c.aov) },
          { label: "New customers", value: num(d.new_customers), delta: delta(d.new_customers, c.new_customers) },
          { label: "Returning rate", value: pct(d.returning_rate), delta: delta(d.returning_rate, c.returning_rate, "none") },
        ]} />
        <Block title="Units by basket size" note={`How many of the day's units came from orders of each size${hasCmp ? ` · against ${nice(c.day)}${c.day_count > 1 ? ` and the ${c.day_count - 1} days before` : ""}, same hours` : ""}`}>
          <div className="grid gap-4 rounded-2xl bg-background-secondary-default p-4 md:grid-cols-2">
            {mix.map(([size, units]) => (
              <Meter key={size} size="sm" label={`${size} ${size === "1" ? "unit" : "units"} per order`} value={d.qty ? (units / d.qty) * 100 : 0}
                     valueLabel={`${num(units)} units · ${pct(ratio(units, d.qty))}${hasCmp ? ` · was ${num(cMix[size] ?? 0)} · ${pct(ratio(cMix[size] ?? 0, c.qty))}` : ""}`} />
            ))}
          </div>
        </Block>
        <Block title="Hour by hour" note={hasCmp ? `Under each figure: ${nice(c.day)}, same hour` : undefined}>
          <DataTable label="Quantity by hour" rows={[...(d.hours ?? [])].reverse()} cols={[
            { h: "Hour (IST)", cell: (r) => hh(r.hour) },
            { h: "Units", cell: (r) => versus(r, "qty", num) },
            { h: "Orders", cell: (r) => versus(r, "orders", num) },
            { h: "Units per order", cell: (r) => versus(r, "qty_per_order", (v) => Number(v).toFixed(2)) },
            { h: "Sales", cell: (r) => versus(r, "sales", inr) },
            { h: "AOV", cell: (r) => versus(r, "aov", inr) },
            { h: "New", cell: (r) => versus(r, "new_customers", num) },
            { h: "Returning", cell: (r) => versus(r, "returning_customers", num) },
          ]} />
        </Block>
      </>}
    </Loaded>
  );
}

/* ------------------------------------------------------------- Inventory */

export function InventorySection({ tick }: P) {
  const s = useApi("inventory", tick);
  const d = s.data, t = (d?.totals ?? {}) as Rec;
  return (
    <Loaded state={s}>
      {d && <>
        <Kpis items={[
          { label: "Variants in stock", value: pct(t.var_in_stock_rate), note: `${num(t.in_stock)} of ${num(t.variants)}` },
          { label: "Sizes in stock", value: pct(t.size_in_stock_rate) },
          { label: "Units on Shopify", value: num(t.units) },
          { label: "Virtual units", value: num(t.virtual_units) },
          { label: "Units on the sheet", value: num(t.sheet_units) },
          { label: "Shopify minus sheet", value: num(t.gap) },
        ]} />
        <Block title="By product" note={`Stock as of ${new Date(d.as_of).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" })} · sheet as of ${nice(d.sheet_as_of)}`}>
          <DataTable label="Inventory by product" rows={d.masters ?? []} cols={[
            { h: "SKU", cell: (r) => r.sku },
            { h: "Product", text: true, cell: (r) => r.title ?? "—" },
            { h: "Variants in stock", cell: (r) => `${num(r.in_stock)} / ${num(r.variants)}` },
            { h: "In-stock rate", cell: (r) => <Chip variant="subtle" color={r.var_in_stock_rate >= 0.65 ? "lime" : r.var_in_stock_rate >= 0.4 ? "yellow" : "rose"}>{pct(r.var_in_stock_rate, 0)}</Chip> },
            { h: "Sizes in stock", cell: (r) => `${num(r.sizes_in_stock)} / ${num(r.sizes)}` },
            { h: "Units", cell: (r) => num(r.units) },
            { h: "Virtual", cell: (r) => num(r.virtual_units) },
            { h: "Sheet units", cell: (r) => num(r.sheet_units) },
            { h: "Gap", cell: (r) => num(r.gap) },
          ]} />
        </Block>
      </>}
    </Loaded>
  );
}

/* ----------------------------------------------------------- Coin orders */

const BUCKETS: Record<string, "lime" | "yellow" | "rose" | "blue" | "neutral"> = { shipped: "lime", ship_now: "blue", call_list: "yellow", address_bad: "rose" };

export function CoinsSection({ tick }: P) {
  const s = useApi("coins", tick), o = useApi("coins/orders?limit=200", tick);
  const d = s.data, sh = (d?.shipment ?? {}) as Rec;
  return (
    <Loaded state={s}>
      {d && <>
        <Kpis items={[
          { label: "Orders", value: num(d.total_orders), note: `${nice(d.first_day)} to ${nice(d.last_day)}` },
          { label: "Orders with a coin", value: num(d.total_coin_orders) },
          { label: "Attach rate", value: pct(d.attach_rate) },
          { label: "Coin cost", value: inr(d.total_cost), note: `₹${num(d.coin_cost)} a coin` },
          { label: "Shipped", value: num(sh.shipped), note: `of ${num(sh.total)}` },
          { label: "Pending", value: num(sh.pending), note: `${num(sh.held)} held` },
        ]} />
        <Block title="Day by day">
          <DataTable label="Coin orders by day" limit={14} rows={[...(d.days ?? [])].reverse()} cols={[
            { h: "Day", cell: (r) => nice(r.day) },
            { h: "Orders", cell: (r) => num(r.orders) },
            { h: "With a coin", cell: (r) => num(r.coin_orders) },
            { h: "Attach rate", cell: (r) => pct(r.attach_rate) },
            { h: "Coin cost", cell: (r) => inr(r.cost) },
            { h: "Prepaid", cell: (r) => num(r.prepaid) },
            { h: "Partial", cell: (r) => num(r.partial) },
            { h: "COD", cell: (r) => num(r.cod) },
            { h: "Ship now", cell: (r) => num(r.ship_now) },
            { h: "To call", cell: (r) => num(r.call_list) },
          ]} />
        </Block>
        <Block title="Latest orders" note={o.data ? `The newest ${num(o.data.rows?.length)} of ${num(o.data.total)}` : "Loading…"}>
          <DataTable label="Coin orders" rows={o.data?.rows ?? []} cols={[
            { h: "Order", cell: (r) => r.order_name },
            { h: "Status", text: true, cell: (r) => <Chip variant="subtle" color={BUCKETS[r.bucket] ?? "neutral"}>{String(r.bucket ?? "—").replaceAll("_", " ")}</Chip> },
            { h: "Placed", text: true, cell: (r) => nice(r.created_at) },
            { h: "City", text: true, cell: (r) => r.city ?? "—" },
            { h: "Payment", text: true, cell: (r) => r.payment ?? "—" },
            { h: "Items", cell: (r) => num(r.item_count) },
            { h: "Coins", cell: (r) => num(r.coins) },
            { h: "Amount", cell: (r) => inr(r.amount) },
          ]} />
        </Block>
      </>}
    </Loaded>
  );
}

/* ----------------------------------------------------- Landing · by page */

export function LandingPagesSection(w: P) {
  const s = useApi(`landing-hourly${winQs(w)}`, w.tick);
  const d = s.data, t = (d?.totals ?? {}) as Rec;
  return (
    <Loaded state={s}>
      {d && <>
        <Kpis items={[
          { label: "Sessions", value: num(t.sessions) },
          { label: "Bounce rate", value: pct(t.bounce_rate) },
          { label: "Add-to-cart rate", value: pct(t.atc_rate) },
          { label: "Orders", value: num(t.orders) },
          { label: "Revenue", value: inr(t.revenue) },
          { label: "Page ROAS", value: x2(t.page_roas) },
        ]} />
        <Block title="By landing page">
          <DataTable label="Landing pages" rows={d.pages ?? []} cols={[
            { h: "Page", cell: (r) => r.landing_page_path || "(none)" },
            { h: "Sessions", cell: (r) => num(r.sessions) },
            { h: "Bounce", cell: (r) => pct(r.bounce_rate) },
            { h: "Add to cart", cell: (r) => pct(r.atc_rate) },
            { h: "Orders", cell: (r) => num(r.orders) },
            { h: "Revenue", cell: (r) => inr(r.revenue) },
            { h: "New-customer sales", cell: (r) => inr(r.new_customer_sales) },
            { h: "Spend", cell: (r) => inr(r.order_spend) },
            { h: "Page ROAS", cell: (r) => x2(r.page_roas) },
          ]} />
        </Block>
        <Block title="By traffic source">
          <DataTable label="Traffic sources" rows={d.sources ?? []} cols={[
            { h: "Source", cell: (r) => r.source ?? "—" },
            { h: "Sessions", cell: (r) => num(r.sessions) },
            { h: "Bounce", cell: (r) => pct(r.bounce_rate) },
            { h: "Add to cart", cell: (r) => pct(r.atc_rate) },
            { h: "Orders", cell: (r) => num(r.orders) },
            { h: "Revenue", cell: (r) => inr(r.revenue) },
            { h: "Meta spend", cell: (r) => inr(r.meta_spend) },
            { h: "Shopify ROAS", cell: (r) => x2(r.shopify_roas) },
          ]} />
        </Block>
      </>}
    </Loaded>
  );
}

/* ------------------------------------------------------- Landing · by ad */

const PAGE_STATUS: Record<string, "lime" | "yellow" | "rose" | "neutral"> = { match: "lime", ok: "lime", mismatch: "rose", unmapped: "yellow" };

export function LandingAdsSection(w: P) {
  const s = useApi(`landing-creatives${winQs(w)}`, w.tick);
  const d = s.data, t = (d?.totals ?? {}) as Rec, f = (d?.funnel ?? {}) as Rec;
  return (
    <Loaded state={s}>
      {d && <>
        <Kpis items={[
          { label: "Store sales", value: inr(f.store_sales), note: `${num(f.store_orders)} orders` },
          { label: "Sales from ads", value: inr(f.ad_sales), note: `${num(f.ad_orders)} orders` },
          { label: "Matched to an ad", value: inr(f.mapped_sales), note: `${num(f.mapped_orders)} orders` },
          { label: "Spend", value: inr(t.spend), note: `${num(d.ad_count)} ads` },
          { label: "Conversion rate", value: pct(t.cvr, 2) },
          { label: "ROAS", value: x2(t.roas) },
        ]} />
        <Block title="By ad" note="Ranked as the tracker returns them; the top 300 ads">
          <DataTable label="Ads" rows={d.ads ?? []} cols={[
            { h: "Ad", cell: (r) => r.ad_name || r.ad_id },
            { h: "Page seen", text: true, cell: (r) => r.seen_page ?? r.landing_page_path ?? "—" },
            { h: "Page check", text: true, cell: (r) => (r.page_status ? <Chip variant="subtle" color={PAGE_STATUS[r.page_status] ?? "neutral"}>{r.page_status}</Chip> : "—") },
            { h: "Spend", cell: (r) => inr(r.spend) },
            { h: "Sessions", cell: (r) => num(r.sessions) },
            { h: "Bounce", cell: (r) => pct(r.bounce_rate) },
            { h: "Orders", cell: (r) => num(r.orders) },
            { h: "Revenue", cell: (r) => inr(r.revenue) },
            { h: "ROAS", cell: (r) => x2(r.roas) },
          ]} />
        </Block>
        <Block title="By landing page of the ads">
          <DataTable label="Landing pages of ads" rows={d.pages ?? []} cols={[
            { h: "Page", cell: (r) => r.landing_page_path || "(no page on the ad)" },
            { h: "Ads", cell: (r) => num(r.ad_count) },
            { h: "Spend", cell: (r) => inr(r.spend) },
            { h: "Sessions", cell: (r) => num(r.sessions) },
            { h: "Orders", cell: (r) => num(r.orders) },
            { h: "Revenue", cell: (r) => inr(r.revenue) },
            { h: "ROAS", cell: (r) => x2(r.roas) },
          ]} />
        </Block>
      </>}
    </Loaded>
  );
}

/* ---------------------------------------------------------------- Offers */

export function OffersSection({ tick }: P) {
  const s = useApi("tracker/offers", tick);
  const d = s.data, days = (d?.days ?? []) as Rec[], last = days[days.length - 1] ?? {}, prev = days[days.length - 2] ?? {};
  return (
    <Loaded state={s}>
      {d && <>
        <Kpis items={[
          { label: `Sales · ${last.day ? nice(last.day) : ""}`, value: inr(last.sales), delta: delta(last.sales, prev.sales) },
          { label: "Orders", value: num(last.orders), delta: delta(last.orders, prev.orders) },
          { label: "Discount given", value: inr(last.given), delta: delta(last.given, prev.given, "none") },
          { label: "Discount rate", value: pct(ratio(last.given, last.sales + last.given)) },
          { label: "Orders with a discount", value: pct(ratio(last.dorders, last.orders)) },
          { label: "Sales with a discount", value: pct(ratio(last.dsales, last.sales)) },
        ]} />
        <Block title="By discount code" note={d.day ? `Orders of ${nice(d.day)}` : undefined}>
          <DataTable label="Discount codes" rows={(d.rows ?? []).map((r: unknown[]) => ({ code: r[0], orders: r[1], sales: r[2], given: r[3], units: r[4] }))} cols={[
            { h: "Code", cell: (r) => r.code },
            { h: "Orders", cell: (r) => num(r.orders) },
            { h: "Sales", cell: (r) => inr(r.sales) },
            { h: "Discount given", cell: (r) => inr(r.given) },
            { h: "Discount rate", cell: (r) => pct(ratio(r.given, r.sales + r.given)) },
            { h: "Units", cell: (r) => num(r.units) },
          ]} />
        </Block>
        <Block title="The last seven days">
          <DataTable label="Offers by day" rows={[...days].reverse()} cols={[
            { h: "Day", cell: (r) => nice(r.day) },
            { h: "Orders", cell: (r) => num(r.orders) },
            { h: "Sales", cell: (r) => inr(r.sales) },
            { h: "Units", cell: (r) => num(r.units) },
            { h: "Discount given", cell: (r) => inr(r.given) },
            { h: "Orders with a discount", cell: (r) => num(r.dorders) },
            { h: "Sales with a discount", cell: (r) => inr(r.dsales) },
          ]} />
        </Block>
      </>}
    </Loaded>
  );
}

/* -------------------------------------------------------------- Audience */

export function AudienceSection(w: P) {
  const s = useApi(`tracker/audience${winQs(w, {})}`, w.tick);
  const [win, setWin] = useState<"today" | "d7">("today");
  const d = s.data, seg = (d?.[win] ?? {}) as Record<string, Rec>;
  const rows: Rec[] = Object.entries(seg).map(([name, v]) => ({ name, ...v }));
  const all = rows.reduce((a, r) => ({ spend: a.spend + r.spend, value: a.value + r.value }), { spend: 0, value: 0 });
  return (
    <Loaded state={s}>
      {d && <>
        <Kpis items={[
          { label: "Meta spend", value: inr(all.spend) },
          { label: "Meta purchase value", value: inr(all.value) },
          { label: "Meta ROAS", value: x2(ratio(all.value, all.spend)) },
          ...rows.map((r) => ({ label: `${r.name} · share of spend`, value: pct(ratio(r.spend, all.spend)), note: `ROAS ${x2(ratio(r.value, r.spend))}` })),
        ]} />
        <Block title="By audience" aside={<Pick label="Window" value={win} onChange={setWin} options={[["today", "Selected day"], ["d7", "Last 7 days"]]} />}>
          <DataTable label="Audiences" rows={rows} cols={[
            { h: "Audience", cell: (r) => r.name },
            { h: "Spend", cell: (r) => inr(r.spend) },
            { h: "Purchase value", cell: (r) => inr(r.value) },
            { h: "ROAS", cell: (r) => x2(ratio(r.value, r.spend)) },
            { h: "Impressions", cell: (r) => num(r.impr) },
            { h: "Reach", cell: (r) => num(r.reach) },
            { h: "Frequency", cell: (r) => (r.reach ? (r.impr / r.reach).toFixed(2) : "—") },
            { h: "CPM", cell: (r) => inr(ratio(r.spend * 1000, r.impr)) },
          ]} />
        </Block>
        <Block title="By campaign" note="The selected day">
          <DataTable label="Campaigns by audience" rows={(d.camps ?? []).map((r: unknown[]) => ({ name: r[0], seg: r[1], spend: r[2], value: r[3], freq: r[4], impr: r[5] }))} cols={[
            { h: "Campaign", cell: (r) => r.name },
            { h: "Audience", text: true, cell: (r) => <Chip variant="subtle" color={r.seg === "New" ? "blue" : r.seg === "Engaged" ? "purple" : "cyan"}>{r.seg}</Chip> },
            { h: "Spend", cell: (r) => inr(r.spend) },
            { h: "Purchase value", cell: (r) => inr(r.value) },
            { h: "ROAS", cell: (r) => x2(ratio(r.value, r.spend)) },
            { h: "Frequency", cell: (r) => (r.freq == null ? "—" : Number(r.freq).toFixed(2)) },
            { h: "Impressions", cell: (r) => num(r.impr) },
          ]} />
        </Block>
      </>}
    </Loaded>
  );
}

/* ---------------------------------------------------------- Budget Board */

export function BudgetSection(w: P) {
  const s = useApi(`tracker/budget${winQs(w, {})}`, w.tick);
  const rows = (s.data?.rows ?? []) as Rec[];
  const daily = rows.filter((r) => !r.life);
  const sum = (list: Rec[], k: string) => list.reduce((a, r) => a + (Number(r[k]) || 0), 0);
  return (
    <Loaded state={s}>
      {s.data && <>
        <Kpis items={[
          { label: "Daily budget", value: inr(sum(daily, "budget")), note: `${daily.length} with a daily budget` },
          { label: "Spent so far", value: inr(sum(rows, "spend")) },
          { label: "Budget used", value: pct(ratio(sum(daily, "spend"), sum(daily, "budget"))) },
          { label: "Purchase value", value: inr(sum(rows, "value")) },
          { label: "ROAS today", value: x2(ratio(sum(rows, "value"), sum(rows, "spend"))) },
          { label: "ROAS · last 7 days", value: x2(ratio(sum(rows, "v7"), sum(rows, "sp7"))) },
        ]} />
        <Block title="Every budget" note="Campaigns and ad sets that hold a budget, on Meta and Google">
          <DataTable label="Budgets" rows={rows} cols={[
            { h: "Name", cell: (r) => r.name },
            { h: "Platform", text: true, cell: (r) => <Chip variant="subtle" color={r.src === "Meta" ? "blue" : "orange"}>{r.src}</Chip> },
            { h: "Level", text: true, cell: (r) => r.level },
            { h: "Bidding", text: true, cell: (r) => r.bid ?? "—" },
            { h: "Budget", cell: (r) => `${inr(r.budget)}${r.life ? " lifetime" : ""}` },
            { h: "Spent", cell: (r) => inr(r.spend) },
            { h: "Used", cell: (r) => (r.life ? "—" : pct(ratio(r.spend, r.budget), 0)) },
            { h: "ROAS today", cell: (r) => x2(ratio(r.value, r.spend)) },
            { h: "Spend · 7 days", cell: (r) => inr(r.sp7) },
            { h: "ROAS · 7 days", cell: (r) => x2(ratio(r.v7, r.sp7)) },
          ]} />
        </Block>
      </>}
    </Loaded>
  );
}

/* ------------------------------------------------------------ Sale orders */

const STAGES: Record<string, [string, "lime" | "yellow" | "rose" | "blue" | "neutral"]> = {
  delivered: ["Delivered", "lime"], in_transit: ["Fulfilled · in transit", "blue"], partially_fulfilled: ["Partially fulfilled", "yellow"],
  unfulfilled: ["Unfulfilled", "neutral"], cancelled: ["Cancelled", "rose"],
};
const PAYMENTS: Record<string, [string, "lime" | "yellow" | "rose" | "blue" | "neutral"]> = {
  paid: ["Paid", "lime"], cod_pending: ["COD · to collect", "yellow"], partially_paid: ["Partially paid", "blue"],
  refunded: ["Refunded", "rose"], voided: ["Voided", "neutral"],
};
type Stage = "all" | keyof typeof STAGES;

/** Where every order of the B2G1 / Black Friday sale (26–30 Nov) stands today. */
export function SaleOrdersSection({ tick }: P) {
  const [stage, setStage] = useState<Stage>("all");
  const s = useApi(`sale-orders?limit=200${stage === "all" ? "" : `&stage=${stage}`}`, tick);
  const d = s.data;
  const of = (list: Rec[] | undefined, key: string) => (list ?? []).find((x) => x.key === key) ?? { orders: 0, sales: 0 };
  const st = (key: string) => of(d?.stages, key), pay = (key: string) => of(d?.payments, key);
  const share = (n: number) => `${pct(ratio(n, d?.orders))} of orders`;
  return (
    <Loaded state={s}>
      {d && <>
        <Kpis items={[
          { label: "Orders", value: num(d.orders), note: `${nice(d.from_day)} to ${nice(d.to_day)}` },
          { label: "Sales", value: inr(d.sales), note: `${num(d.offer_orders)} orders with the offer` },
          { label: "Delivered", value: num(st("delivered").orders), note: share(st("delivered").orders) },
          { label: "Fulfilled · in transit", value: num(st("in_transit").orders), note: share(st("in_transit").orders) },
          { label: "Partially fulfilled", value: num(st("partially_fulfilled").orders), note: share(st("partially_fulfilled").orders) },
          { label: "Unfulfilled", value: num(st("unfulfilled").orders), note: share(st("unfulfilled").orders) },
          { label: "Cancelled", value: num(st("cancelled").orders), note: share(st("cancelled").orders) },
          { label: "Payment done", value: num(pay("paid").orders), note: inr(pay("paid").sales) },
          { label: "COD · to collect", value: num(pay("cod_pending").orders), note: inr(pay("cod_pending").sales) },
          { label: "Partially paid", value: num(pay("partially_paid").orders), note: inr(pay("partially_paid").sales) },
          { label: "Refunded", value: num(d.refunded_orders), note: inr(d.refunded_amount) },
          { label: "Voided", value: num(pay("voided").orders), note: inr(pay("voided").sales) },
        ]} />
        <Block title="Day by day" note="By the day the order was placed · status as it stands now">
          <DataTable label="Sale orders by day" rows={d.days ?? []} cols={[
            { h: "Day", cell: (r) => nice(r.day) },
            { h: "Orders", cell: (r) => num(r.orders) },
            { h: "Sales", cell: (r) => inr(r.sales) },
            { h: "Delivered", cell: (r) => num(r.delivered) },
            { h: "In transit", cell: (r) => num(r.in_transit) },
            { h: "Partially fulfilled", cell: (r) => num(r.partially_fulfilled) },
            { h: "Unfulfilled", cell: (r) => num(r.unfulfilled) },
            { h: "Cancelled", cell: (r) => num(r.cancelled) },
            { h: "Paid", cell: (r) => num(r.paid) },
            { h: "COD to collect", cell: (r) => num(r.cod_pending) },
          ]} />
        </Block>
        <Block title="Orders" note={`The newest ${num(d.rows?.length)} of ${num(d.total)}`}
               aside={<Pick label="Order status" value={stage} onChange={setStage}
                            options={[["all", "All"], ...Object.entries(STAGES).map(([k, v]) => [k, v[0]] as [Stage, string])]} />}>
          <DataTable label="Sale orders" rows={d.rows ?? []} cols={[
            { h: "Order", cell: (r) => r.order_name },
            { h: "Status", text: true, cell: (r) => <Chip variant="subtle" color={STAGES[r.stage]?.[1] ?? "neutral"}>{STAGES[r.stage]?.[0] ?? r.stage}</Chip> },
            { h: "Payment", text: true, cell: (r) => <Chip variant="subtle" color={PAYMENTS[r.payment]?.[1] ?? "neutral"}>{PAYMENTS[r.payment]?.[0] ?? r.payment}</Chip> },
            { h: "Placed", text: true, cell: (r) => nice(r.created_at) },
            { h: "City", text: true, cell: (r) => r.city ?? "—" },
            { h: "Courier", text: true, cell: (r) => r.carrier ?? "—" },
            { h: "Offer", text: true, cell: (r) => (r.offer ? "Yes" : "—") },
            { h: "Amount", cell: (r) => inr(r.amount) },
            { h: "Refunded", cell: (r) => (r.refunded ? inr(r.refunded) : "—") },
          ]} />
        </Block>
      </>}
    </Loaded>
  );
}

/* --------------------------------------------------------------- Sources */

const SOURCES: [string, string, string][] = [
  ["Hourly Tracker, Live P&L, Campaigns", "Shopify orders and sessions, Meta, Google Ads and Kwikchat spend", "Every hour"],
  ["Quantity", "Shopify order lines", "Every hour"],
  ["Inventory", "Shopify stock, the production sheet and the virtual stock file", "Every hour; the sheet and file when they are loaded"],
  ["Coin Orders", "Shopify orders that carry a silver coin", "Every hour"],
  ["B2G1 Orders", "Shopify orders placed 26–30 Nov, with Shopify's payment, fulfilment and delivery status", "Every hour"],
  ["Landing pages · by page and by ad", "Shopify sessions and orders, joined to Meta ads by landing page", "Every hour"],
  ["Offers", "Shopify discount codes on orders", "Nightly"],
  ["Audience, Budget Board", "Meta audience breakdown and budgets; Google Ads budgets", "Every hour"],
];

export function SourcesSection({ tick }: P) {
  const s = useApi("kwikchat/status", tick);
  return (
    <div className="flex flex-col gap-8">
      <Block title="Where each figure comes from" note="To check a number, compare it with the source named here">
        <DataTable label="Sources" rows={SOURCES.map(([section, source, refresh]) => ({ section, source, refresh }))} cols={[
          { h: "Section", cell: (r) => r.section },
          { h: "Source", text: true, cell: (r) => r.source },
          { h: "Refreshed", text: true, cell: (r) => r.refresh },
        ]} />
      </Block>
      <Loaded state={s}>
        <Block title="Kwikchat spend files" note={s.data?.covered_to ? `Loaded through ${nice(s.data.covered_to)}` : undefined}>
          <DataTable label="Kwikchat accounts" rows={s.data?.accounts ?? []} cols={[
            { h: "Account", cell: (r) => r.account },
            { h: "First day", text: true, cell: (r) => nice(r.first_day) },
            { h: "Loaded through", text: true, cell: (r) => nice(r.updated_to) },
            { h: "Days", cell: (r) => num(r.days) },
            { h: "Total spend", cell: (r) => inr(r.total) },
          ]} />
        </Block>
      </Loaded>
    </div>
  );
}
