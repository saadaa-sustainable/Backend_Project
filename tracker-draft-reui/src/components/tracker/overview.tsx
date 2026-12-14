"use client";

import { ArrowRightIcon } from "lucide-react";

import { Badge } from "@/components/reui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardAction, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Block, Kpis, Loaded } from "@/components/tracker/kit";
import { SourceLogo } from "@/components/tracker/source-logo";
import { useAssumptions } from "@/components/tracker/pnl";
import { computePnl } from "@/lib/pnl";
import { delta, hh, inr, nice, num, pct, useApi, winQs, x2, type Rec, type Win } from "@/lib/tracker";

type Level = "act" | "watch" | "ok";
const LEVEL: Record<Level, [label: string, variant: "destructive-light" | "warning-light" | "success-light"]> = {
  act: ["Act", "destructive-light"], watch: ["Watch", "warning-light"], ok: ["On track", "success-light"],
};
export type Signal = { level: Level; title: string; evidence: string; to: string; cta: string };

const rel = (now?: number | null, then?: number | null) => (now != null && then ? (now - then) / then : null);
const signed = (v: number) => `${v > 0 ? "+" : ""}${(v * 100).toFixed(1)}%`;

/** The rules behind "What needs a decision". Each compares figures already on the tracker; none forecasts. */
export function signals(t: Rec, c: Rec | null, p: ReturnType<typeof computePnl>, behind: string[]): Signal[] {
  const out: Signal[] = [];
  if (p.roas != null && p.beRoas != null) {
    const level: Level = p.roas < p.beRoas ? "act" : p.targetRoas != null && p.roas < p.targetRoas ? "watch" : "ok";
    out.push({
      level, to: "pnl", cta: "Open Live P&L",
      title: level === "act" ? "Ad spend is running below break-even" : level === "watch" ? "ROAS clears break-even but not the target margin" : "ROAS is above the target margin",
      evidence: `ROAS ${x2(p.roas)} · break-even ${x2(p.beRoas)}${p.targetRoas != null ? ` · target ${x2(p.targetRoas)}` : ""}`,
    });
  }
  out.push({
    level: p.cm < 0 ? "act" : "ok", to: "pnl", cta: "Open Live P&L",
    title: p.cm < 0 ? "The period is losing money after ad spend" : "Contribution margin is positive",
    evidence: `Contribution ${inr(p.cm)}${p.cmPct != null ? ` · ${pct(p.cmPct)} of realisable sales` : ""} (modelled)`,
  });
  const cr = rel(t.conversion_rate, c?.conversion_rate);
  if (cr != null) out.push({
    level: cr <= -0.1 ? "watch" : "ok", to: "pages", cta: "Open landing pages",
    title: cr <= -0.1 ? "Conversion rate has dropped" : "Conversion rate is holding",
    evidence: `${pct(t.conversion_rate, 2)} against ${pct(c?.conversion_rate, 2)} (${signed(cr)})`,
  });
  const spend = rel(t.spend, c?.spend), sales = rel(t.revenue, c?.revenue);
  if (spend != null && sales != null) out.push({
    level: spend - sales > 0.1 ? "watch" : "ok", to: "budget", cta: "Open Budget Board",
    title: spend - sales > 0.1 ? "Spend is growing faster than sales" : "Spend is moving in step with sales",
    evidence: `Spend ${signed(spend)} · sales ${signed(sales)} against the comparison`,
  });
  out.push({
    level: behind.length ? "watch" : "ok", to: "sources", cta: "Open Sources",
    title: behind.length ? `${behind.join(", ")} ${behind.length > 1 ? "are" : "is"} behind` : "Every source is up to date",
    evidence: behind.length ? "Figures that depend on it are understated until it catches up." : "All connected sources have reported for the latest hour.",
  });
  const order: Level[] = ["act", "watch", "ok"];
  return out.sort((a, b) => order.indexOf(a.level) - order.indexOf(b.level));
}
console.assert(signals({}, null, { roas: 1, beRoas: 2, targetRoas: 3, cm: -5, cmPct: null } as ReturnType<typeof computePnl>, [])[0].level === "act", "signals: below break-even is Act and sorts first");

type Source = { name: string; feeds: string; through: string; behind: boolean; manual?: boolean };
/** Each connected source and how far it has reported, read from the data itself. */
export function sourceHealth(d: Rec | null, kwik: Rec | null): Source[] {
  if (!d?.today) return [];
  const rows: Rec[] = d.rows ?? [], latest: number = d.latest_hour ?? 0, today = d.today.day as string;
  const last = (key: string) => rows.reduce<number | null>((m, r) => (r[key] != null ? Math.max(m ?? -1, r.hour_of_day ?? 0) : m), null);
  // An hour is still being written while it is the latest, so one hour of lag is normal.
  const hourly = (name: string, feeds: string, key: string, lag = 1): Source => {
    const h = last(key);
    return { name, feeds, through: h == null ? "nothing yet today" : `through ${hh(h)}`, behind: h == null || latest - h > lag };
  };
  const g: string | null = d.today.google_spend_as_of;
  const k: string | null = kwik?.covered_to ?? ((kwik?.accounts ?? []) as Rec[]).map((x) => x.updated_to as string).sort().pop() ?? null;
  return [
    hourly("Shopify", "Orders, sales, sessions", "sessions"),
    hourly("Meta Ads", "Spend, impressions", "meta_spend"),
    { name: "Google Ads", feeds: "Spend (day total, shared across hours)", through: g ? `as of ${new Date(g).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", timeZone: "Asia/Kolkata" })} IST` : "nothing yet today", behind: !g || !g.startsWith(today.slice(0, 8)) },
    // GA4 publishes late by design; three hours is treated as normal.
    hourly("GA4", "ARPU, first-click attribution", "ga4_arpu", 3),
    { name: "Kwikchat", feeds: "WhatsApp spend", manual: true, through: k ? `loaded through ${nice(k)}` : "no file loaded", behind: !k || (Date.parse(today) - Date.parse(k)) / 86_400_000 > 3 },
  ];
}

export function SourceCards({ sources }: { sources: Source[] }) {
  return (
    <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-5">
      {sources.map((s) => (
        <Card key={s.name} size="sm">
          <CardHeader>
            <CardTitle className="flex items-center gap-2"><SourceLogo name={s.name} className="size-4" />{s.name}</CardTitle>
            <CardDescription>{s.feeds}</CardDescription>
            <CardAction><Badge size="sm" variant={s.behind ? "warning-light" : "success-light"}>{s.behind ? "Behind" : s.manual ? "Loaded" : "Live"}</Badge></CardAction>
          </CardHeader>
          <CardContent className="text-xs text-muted-foreground tabular-nums">{s.manual ? "Manual upload · " : ""}{s.through}</CardContent>
        </Card>
      ))}
    </div>
  );
}

/** The first screen: where the business stands, what needs a decision, and whether the data can be trusted. */
export function OverviewSection({ win, go }: { win: Win; go: (tab: string) => void }) {
  const s = useApi<Rec>(`hourly-tracker${winQs(win, { range: true, cmp: true })}`, win.tick);
  const kwik = useApi<Rec>("kwikchat/status", win.tick).data;
  const [a] = useAssumptions();
  const t: Rec = s.data?.today ?? {}, c: Rec | null = s.data?.compare ?? null;
  const p = computePnl(t, a);
  // Source lag is only meaningful for today; a past period is complete by definition.
  const sources = win.day ? [] : sourceHealth(s.data, kwik);
  const list = s.data ? signals(t, c, p, sources.filter((x) => x.behind).map((x) => x.name)) : [];
  const open = list.filter((x) => x.level !== "ok").length;

  return (
    <Loaded state={s}>
      <Kpis items={[
        { label: "Total sales", value: inr(t.revenue), delta: delta(t.revenue, c?.revenue) },
        { label: "Orders", value: num(t.orders), delta: delta(t.orders, c?.orders) },
        { label: "Ad spend", value: inr(t.spend), delta: delta(t.spend, c?.spend, "none") },
        { label: "Blended ROAS", value: x2(t.mer), delta: delta(t.mer, c?.mer), note: p.beRoas != null ? `break-even ${x2(p.beRoas)}` : undefined },
        { label: "Conversion rate", value: pct(t.conversion_rate, 2), delta: delta(t.conversion_rate, c?.conversion_rate) },
        { label: "Contribution margin", value: inr(p.cm), note: p.cmPct != null ? `${pct(p.cmPct)} · modelled` : "modelled" },
      ]} />

      <Block title="What needs a decision" note={open ? `${open} of ${list.length} checks need attention${c ? `, against ${nice(c.day)}` : ""}.` : "Every check is on track."}>
        <Card size="sm" className="gap-0 py-0">
          {list.map((x) => (
            <div key={x.title} className="flex flex-wrap items-center gap-3 border-b px-4 py-3 last:border-b-0">
              <Badge size="sm" variant={LEVEL[x.level][1]} className="w-16 justify-center">{LEVEL[x.level][0]}</Badge>
              <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                <span className="text-sm font-medium">{x.title}</span>
                <span className="text-xs text-muted-foreground tabular-nums">{x.evidence}</span>
              </div>
              <Button variant="ghost" size="sm" onClick={() => go(x.to)}>{x.cta}<ArrowRightIcon aria-hidden="true" /></Button>
            </div>
          ))}
        </Card>
      </Block>

      {sources.length > 0 && (
        <Block title="Connected sources" note="How far each source has reported today. A source that is behind understates the figures built on it."
               aside={<Button variant="outline" size="sm" onClick={() => go("sources")}>Where each figure comes from</Button>}>
          <SourceCards sources={sources} />
        </Block>
      )}
    </Loaded>
  );
}
