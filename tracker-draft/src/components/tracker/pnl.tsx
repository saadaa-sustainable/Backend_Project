"use client";

import { useEffect, useState, type ReactNode } from "react";
import { Chip } from "@/components/base/badges/chip";
import { Button } from "@/components/base/buttons/button";
import { InputBase } from "@/components/base/input/input";
import { Block, DataTable, Loaded, chipFor } from "@/components/tracker/kit";
import { PNL_DEFAULTS, PNL_FIELDS, PNL_KEY, computePnl, type Assumptions, type Pnl } from "@/lib/pnl";
import { delta, hh, inr, nice, num, pct, useApi, winQs, type Rec, type Win } from "@/lib/tracker";
import { cx } from "@/utils/cx";

/** The assumptions, kept in this browser under the live tracker's own key. */
export function useAssumptions() {
  const [a, setA] = useState<Assumptions>(PNL_DEFAULTS);
  // Read after mount: the server render has no localStorage to read.
  useEffect(() => { try { const raw = localStorage.getItem(PNL_KEY); if (raw) {
    const s = JSON.parse(raw);
    // The live tracker's one-time migrations: an old stored default would
    // double-deduct cancellation (v2) or wipe ad spend out of the P&L (v3).
    if (!(s.pnlV >= 2) && s.extraCancelRate === 0.05) s.extraCancelRate = 0;
    if (!(s.pnlV >= 3) && s.adPerOrder === 0) s.adPerOrder = null;
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setA({ ...PNL_DEFAULTS, ...s });
  } } catch {} }, []);
  const set = (next: Assumptions) => { setA(next); try { localStorage.setItem(PNL_KEY, JSON.stringify({ ...next, pnlV: 3 })); } catch {} };
  return [a, set] as const;
}

const minus = (v: number) => (v < 0 ? `+ ${inr(-v)}` : `− ${inr(v)}`);
const xx = (v: number | null) => (v == null ? "—" : `${v.toFixed(2)}×`);

function Row({ label, note, value, was, change, strong }: { label: string; note?: string; value: string; was?: string | null; change?: ReactNode; strong?: boolean }) {
  return (
    <div className="flex items-baseline justify-between gap-4 border-b border-separator-border py-2">
      <span className={cx("min-w-0", strong ? "text-body-medium text-text-primary" : "text-body-regular text-text-secondary")}>
        {label}{note && <em className="ms-2 text-body-2-medium text-text-tertiary not-italic">{note}</em>}
      </span>
      <span className="flex shrink-0 items-baseline gap-3 tabular-nums">
        {was && <span className="text-body-2-medium text-text-tertiary">{was}</span>}
        <span className={cx(strong ? "text-body-medium" : "text-body-regular", "text-text-primary")}>{value}</span>
        {change}
      </span>
    </div>
  );
}

function Step({ cap, children }: { cap: string; children: ReactNode }) {
  return (
    <div className="flex flex-col">
      <p className="pb-1 text-caption-1-medium text-text-tertiary">{cap}</p>
      {children}
    </div>
  );
}

const Big = ({ label, value, sub, tone }: { label: string; value: string; sub?: ReactNode; tone?: "good" | "bad" }) => (
  <div className="flex flex-col gap-1 py-2">
    <div className="flex items-baseline justify-between gap-4">
      <span className="text-headline-medium text-text-primary">{label}</span>
      <span className={cx("text-title-2-medium tabular-nums", tone === "bad" ? "text-text-error-primary" : tone === "good" ? "text-state-success-text" : "text-text-primary")}>{value}</span>
    </div>
    {sub && <div className="flex flex-wrap items-center justify-end gap-2 text-body-2-medium text-text-tertiary tabular-nums">{sub}</div>}
  </div>
);

/** The assumptions panel: twelve editable rates and costs, saved as they are typed. */
export function AssumptionsPanel({ a, set, d }: { a: Assumptions; set: (a: Assumptions) => void; d: Pnl }) {
  return (
    <section className="flex flex-col gap-3 rounded-2xl bg-background-secondary-default p-4">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-body-medium text-text-primary">Assumptions</h3>
        <Button variant="secondary" size="small" onClick={() => set(PNL_DEFAULTS)}>Reset</Button>
      </div>
      {PNL_FIELDS.map(([key, label, isPct, signed]) => {
        const measured = key === "adPerOrder" && !d.adAssumed;
        const shown = measured ? (d.adPerOrder == null ? 0 : +d.adPerOrder.toFixed(2)) : isPct ? +((a[key] as number) * 100).toFixed(2) : (a[key] as number);
        return (
          <label key={key} className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 text-body-regular text-text-secondary">
            <span>{label}</span>
            <span className="flex items-center gap-2">
              {key === "adPerOrder" && d.adAssumed && (
                <Button variant="secondary" size="small" onClick={() => set({ ...a, adPerOrder: null })}>Use measured</Button>
              )}
              <InputBase size="small" type="number" aria-label={label} step={isPct ? 0.1 : 1} min={signed ? undefined : 0}
                         fieldClassName="w-28" className="text-end tabular-nums" value={shown}
                         trailingAddon={<span className="text-body-2-medium text-text-tertiary">{isPct ? "%" : "₹"}</span>}
                         onChange={(e) => {
                           const v = parseFloat(e.target.value);
                           if (!Number.isFinite(v) || (!signed && v < 0)) return;
                           set({ ...a, [key]: isPct ? v / 100 : v });
                         }} />
            </span>
            {key === "adPerOrder" && (
              <em className="basis-full text-body-2-medium text-text-tertiary not-italic">
                {d.adAssumed ? `Assumed. Measured spend was ${inr(d.measuredAd)}.` : `Measured: ${inr(d.adSpend)} of spend across ${num(d.adOrders)} orders. Edit to model another.`}
              </em>
            )}
          </label>
        );
      })}
      <p className="text-body-2-medium text-text-tertiary">
        Saved in this browser. COGS and PG fees apply to realisable sales. Cancellations are already out of Total sales, so Further
        cancellation starts at nil. Target margin costs nothing; it only sets the second ROAS below.
      </p>
    </section>
  );
}

/** The whole ledger for one bucket: measured sales, allowances, deductions, margin, and where the ROAS sits. */
export function PnlLedger({ t, c, cmpDay, a, set }: { t: Rec; c: Rec | null; cmpDay: string | null; a: Assumptions; set: (a: Assumptions) => void }) {
  const d = computePnl(t, a), p = c ? computePnl(c, a) : null;
  const chg = (now: number | null, was: number | null | undefined, good: "up" | "down" = "down") => (p ? chipFor(delta(now, was, good)) : null);
  const ded: { key: "adSpend" | "adGst" | "logistics" | "pgFees" | "coins" | "exchangeCost" | "cogs"; label: string; note: string }[] = [
    { key: "adSpend", label: "Ad spend", note: d.adAssumed ? `${inr(a.adPerOrder)} / order assumed` : [["Meta", d.metaSpend], ["Google", d.googleSpend], ["Kwikchat", d.kwikSpend]].filter((x) => x[1] != null).map(([n, v]) => `${n} ${inr(v as number)}`).join(" · ") },
    { key: "adGst", label: "GST on ad spend", note: "" },
    { key: "logistics", label: "Logistics", note: `${num(d.orders)} orders placed` },
    { key: "pgFees", label: "PG fees", note: "" },
    { key: "coins", label: "Silver coin", note: `${num(d.coinQty)} coins in ${num(d.coinOrders)} orders` },
    { key: "exchangeCost", label: "Exchanges", note: `${num(Math.round(d.exchanges))} at ${inr(a.exchangeCost)} each` },
    { key: "cogs", label: "COGS", note: "" },
  ];
  const maxDed = Math.max(1, ...ded.map((x) => Math.abs(d[x.key])));
  const b = d.bd?.ok ? d.bd : null, pb = p?.bd?.ok ? p.bd : null;
  const bdLine = (label: string, key: "gross" | "discounts" | "reversals" | "netSales" | "shipping" | "returnFees" | "taxes" | "other" | "total", good: "up" | "down", note?: string, strong?: boolean) =>
    b && <Row key={key} label={label} note={note} strong={strong} value={inr(b[key])} was={pb ? inr(pb[key]) : null} change={chg(Math.abs(b[key]), pb ? Math.abs(pb[key]) : null, good)} />;
  const noAllowance = !d.refunds && !d.extraCancellation && !d.rto && !d.incReturns;
  const tone = d.cm < 0 ? "bad" : "good";

  return (
    <div className="grid items-start gap-6 lg:grid-cols-3">
      <div className="flex min-w-0 flex-col gap-6 lg:col-span-2">
        <Step cap="Measured · Shopify's own figure, stored verbatim">
          <Big label="Total sales" value={inr(d.sales)} sub={p && <>{cmpDay} <strong className="text-text-secondary">{inr(p.sales)}</strong> {chg(d.sales, p.sales, "up")}</>} />
          {b && <>
            <p className="pt-2 pb-1 text-caption-1-medium text-text-tertiary">Total sales breakdown · Shopify&rsquo;s own lines</p>
            {bdLine("Gross sales", "gross", "up")}
            {bdLine("Discounts", "discounts", "down", b.gross ? `${pct(-b.discounts / b.gross)} of gross` : undefined)}
            {bdLine("Sales reversals", "reversals", "down", "cancellations, dated by the cancellation")}
            {bdLine("Net sales", "netSales", "up", undefined, true)}
            {bdLine("Shipping charges", "shipping", "up")}
            {bdLine("Return fees", "returnFees", "up")}
            {bdLine("Taxes", "taxes", "up")}
            {(b.other || pb?.other) ? bdLine("Duties & additional fees", "other", "up") : null}
            {bdLine("Total sales", "total", "up", undefined, true)}
          </>}
        </Step>

        <Step cap="Allowances · what we expect not to keep">
          {noAllowance && <p className="py-2 text-body-regular text-text-tertiary">None set. Cancellations are already out of Total sales, and nothing else is deducted until a rate is entered beside this. Realisable sales therefore equals Total sales.</p>}
          {(d.refunds > 0 || (p?.refunds ?? 0) > 0) && <Row label="− Refunds" note="on orders that still stand" value={minus(d.refunds)} was={p ? minus(p.refunds) : null} change={chg(d.refunds, p?.refunds)} />}
          {(d.extraCancellation || p?.extraCancellation) ? <Row label="− Further cancellation" note={`${pct(a.extraCancelRate)} allowance · ${num(d.cancelledOrders)} of ${num(d.orders)} cancelled, already out via reversals`} value={minus(d.extraCancellation)} was={p ? minus(p.extraCancellation) : null} change={chg(d.extraCancellation, p?.extraCancellation)} /> : null}
          {(d.rto || p?.rto) ? <Row label="− RTO impact" note={`${pct(a.rtoRate)} allowance · dispatched, refused, carried back`} value={minus(d.rto)} was={p ? minus(p.rto) : null} change={chg(d.rto, p?.rto)} /> : null}
          {(d.incReturns || p?.incReturns) ? <Row label="− Incremental returns" note={`${pct(a.returnsRate)} allowance · beyond the reversals already booked`} value={minus(d.incReturns)} was={p ? minus(p.incReturns) : null} change={chg(d.incReturns, p?.incReturns)} /> : null}
        </Step>

        <Step cap={`${num(d.orders)} orders · ${num(d.units)} units`}>
          <Big label="Realisable sales" value={inr(d.net)} sub={p && <>{cmpDay} <strong className="text-text-secondary">{inr(p.net)}</strong> {chg(d.net, p.net, "up")}</>} />
          <div className="grid grid-cols-2 gap-px overflow-hidden rounded-2xl border border-border-table bg-separator-border md:grid-cols-3">
            {([
              b?.aov != null && ["Shopify AOV", inr(b.aov), `net sales less reversals ÷ ${num(b.orders)} orders`, chg(b.aov, pb?.aov, "up")],
              d.aov != null && ["Net sales / order", inr(d.aov), `net sales ÷ ${num(d.orders)} orders`, chg(d.aov, p?.aov, "up")],
              b?.revPerOrder != null && ["Sales reversals / order", inr(b.revPerOrder), "already out of Total sales, shown not deducted", chg(b.revPerOrder, pb?.revPerOrder)],
              d.asp != null && ["Net sales / unit", inr(d.asp), `net sales ÷ ${num(d.units)} units`, chg(d.asp, p?.asp, "up")],
              ["Units / order", d.orders ? `× ${(d.units / d.orders).toFixed(2)}` : "—", `${num(d.units)} units ÷ ${num(d.orders)} orders`, chg(d.orders ? d.units / d.orders : null, p?.orders ? p.units / p.orders : null, "up")],
              ["Ad spend / order", inr(d.adPerOrder), d.adAssumed ? `assumed, overriding ${inr(d.measuredAd)} measured` : `measured spend ÷ ${num(d.adOrders)} orders`, chg(d.adPerOrder, p?.adPerOrder)],
            ].filter(Boolean) as [string, string, string, ReactNode][]).map(([k, v, note, change]) => (
              <div key={k} className="flex flex-col gap-0.5 bg-background-full p-3">
                <span className="text-body-2-medium text-text-secondary">{k}</span>
                <span className="flex flex-wrap items-center gap-2"><strong className="text-headline-medium text-text-primary tabular-nums">{v}</strong>{change}</span>
                <em className="text-caption-1-medium text-text-tertiary not-italic">{note}</em>
              </div>
            ))}
          </div>
        </Step>

        <Step cap="Contribution margin breakdown · modelled from the assumptions beside this">
          {ded.map((x) => (
            <div key={x.key} className="grid grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)_auto] items-center gap-4 border-b border-separator-border py-2">
              <span className="min-w-0 text-body-regular text-text-secondary">{x.label}{x.note && <em className="ms-2 text-body-2-medium text-text-tertiary not-italic">{x.note}</em>}</span>
              {/* One scale for every deduction, so the bars compare with each other. */}
              <span className="h-1.5 overflow-hidden rounded-full bg-background-secondary-default" aria-hidden>
                <span className="block h-full rounded-full" style={{ width: `${(Math.abs(d[x.key]) / maxDed) * 100}%`, background: "var(--color-text-tertiary)" }} />
              </span>
              <span className="flex items-baseline justify-end gap-3 tabular-nums">
                <em className="text-body-2-medium text-text-tertiary not-italic">{d.orders ? `${inr(d[x.key] / (x.key === "adSpend" ? d.adOrders || 1 : d.orders))} / order` : ""}{d.sales ? ` · ${pct(d[x.key] / d.sales)}` : ""}</em>
                <span className="text-body-regular text-text-primary">{minus(d[x.key])}</span>
                {chg(d[x.key], p?.[x.key])}
              </span>
            </div>
          ))}
          <Row strong label="Total deductions" value={minus(d.totalDed)} was={p ? minus(p.totalDed) : null} change={chg(d.totalDed, p?.totalDed)}
               note={d.orders && d.sales ? `${inr(d.totalDed / d.orders)} / order · ${pct(d.totalDed / d.sales)}` : undefined} />
        </Step>

        <div className="rounded-2xl bg-background-secondary-default px-4 py-2">
          <Big label="Contribution margin" tone={tone} value={`${pct(d.cmPct)} · ${inr(d.cm)}`}
               sub={<>
                 {d.orders ? <span>÷ {num(d.orders)} orders = <strong className="text-text-secondary">{inr(d.cm / d.orders)}</strong> contribution / order</span> : null}
                 {p && <span>{cmpDay} at the same hour <strong className="text-text-secondary">{inr(p.cm)}</strong> · {pct(p.cmPct)} {chg(d.cm, p.cm, "up")}</span>}
               </>} />
        </div>
      </div>

      <div className="flex min-w-0 flex-col gap-4">
        <AssumptionsPanel a={a} set={set} d={d} />
        <section className="flex flex-col rounded-2xl border border-border-table p-4">
          <h3 className="pb-1 text-body-medium text-text-primary">Where the line sits</h3>
          {([
            ["ROAS achieved", xx(d.roas), d.roas == null ? "no spend to divide by" : d.beRoas != null ? (d.roas >= d.beRoas ? "above break-even" : "below break-even") : ""],
            ["Break-even ROAS", xx(d.beRoas), d.beRoas == null ? "no contribution before ads" : ""],
            [`ROAS at ${pct(a.minMargin, 0)}`, xx(d.targetRoas), d.targetRoas == null ? `above the ${pct(d.preAdMargin)} available` : ""],
            ["Orders cancelled", pct(d.cancelPct), ""],
            ["Coin orders", pct(d.coinPct), ""],
            ["Units sold", num(d.units), ""],
            ["Exchanges", num(Math.round(d.exchanges)), ""],
          ] as [string, string, string][]).map(([k, v, note]) => <Row key={k} label={k} note={note || undefined} value={v} />)}
          <div className="flex items-baseline justify-between gap-4 pt-2">
            <span className="text-body-regular text-text-secondary">{d.cm < 0 ? "Break-even needs" : "Above break-even"}</span>
            <Chip variant="bold" color={d.cm < 0 ? "rose" : "lime"}>{inr(Math.abs(d.cm))}</Chip>
          </div>
        </section>
      </div>
    </div>
  );
}

export function PnlSection(w: Win) {
  const s = useApi(`hourly-tracker${winQs(w, { range: true, cmp: true })}`, w.tick);
  const [a, set] = useAssumptions();
  const t = s.data?.today as Rec | undefined, c = (s.data?.compare ?? null) as Rec | null;
  const cmpDay = c?.day ? nice(c.day) : null;
  const byHour = new Map<number, Rec>(((s.data?.compare_rows ?? []) as Rec[]).map((r) => [r.hour_of_day, r]));
  const hours = ((s.data?.rows ?? []) as Rec[]).filter((r) => (r.pnl_orders || 0) > 0)
    .map((r) => ({ h: r.hour_of_day as number, p: computePnl(r, a), q: byHour.has(r.hour_of_day) ? computePnl(byHour.get(r.hour_of_day) as Rec, a) : null }))
    .sort((x, y) => y.h - x.h);
  const worst = Math.max(1, ...hours.map((x) => Math.abs(x.p.cm)));
  return (
    <Loaded state={s}>
      {t && !t.pnl_orders && <p className="text-body-regular text-text-tertiary">No orders recorded for this day yet.</p>}
      {t?.pnl_orders ? <>
        <p className="text-body-regular text-text-secondary">Day to date{cmpDay ? ` · against ${cmpDay}, same hours` : ""}</p>
        <PnlLedger t={t} c={c} cmpDay={cmpDay} a={a} set={set} />
        <Block title="Hour by hour" note="Same assumptions. Bars are contribution margin, right for a profit and left for a loss, on one scale.">
          <DataTable label="P&L by hour" rows={hours} cols={[
            { h: "Hour", cell: (r) => <>{hh(r.h)}{r.h === s.data?.latest_hour && <Chip variant="subtle" color="blue" className="ms-2">live</Chip>}</> },
            { h: "Sales", cell: (r) => inr(r.p.sales) },
            { h: "Orders", cell: (r) => num(r.p.orders) },
            { h: "Net / unit", cell: (r) => inr(r.p.asp) },
            { h: "Net / order", cell: (r) => inr(r.p.aov) },
            { h: "Realisable", cell: (r) => inr(r.p.net) },
            { h: "Spend", cell: (r) => inr(r.p.adSpend) },
            { h: "CM", cell: (r) => <span className={r.p.cm < 0 ? "text-text-error-primary" : "text-state-success-text"}>{inr(r.p.cm)}</span> },
            { h: "CM %", cell: (r) => pct(r.p.cmPct) },
            ...(byHour.size ? [{ h: `vs ${cmpDay ?? "comparison"}`, cell: (r: Rec) => chipFor(r.q ? delta(r.p.cm, r.q.cm) : undefined) }] : []),
            { h: "Margin", text: true, cell: (r) => (
              <span className="relative block h-2 w-40 rounded-full bg-background-secondary-default" aria-hidden>
                <span className="absolute top-0 h-2 rounded-full" style={{
                  width: `${Math.min(Math.abs(r.p.cm) / worst, 1) * 50}%`,
                  ...(r.p.cm >= 0 ? { insetInlineStart: "50%", background: "var(--color-chart-2-active)" } : { insetInlineEnd: "50%", background: "var(--color-text-error-primary)" }),
                }} />
              </span>
            ) },
          ]} />
        </Block>
      </> : null}
    </Loaded>
  );
}
