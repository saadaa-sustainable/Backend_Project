"use client";

import { useEffect, useState } from "react";
import { Chip } from "@/components/base/badges/chip";
import { Skeleton } from "@/components/base/skeleton/skeleton";
import { Block, DataTable, Kpis } from "@/components/tracker/kit";
import { apiUrl, wakeFetch, inr, nice, num, ratio, x2, type Rec } from "@/lib/tracker";

/** The whole name, ignoring case and outer spaces. A part of a name is not a match. */
export const sameName = (a: string, b: string) => a.trim().toLowerCase() === b.trim().toLowerCase();
console.assert(sameName(" ncp+ct ", "NCP+CT") && !sameName("NCP", "NCP+CT"), "sameName");

const get = (path: string) => wakeFetch(apiUrl(path)).then((r) => (r.ok ? r.json() : Promise.reject(new Error(`the tracker API answered ${r.status}`))));
/** The Meta campaigns whose WHOLE name is `name`, ignoring case. A partial name finds none. */
export async function findMeta(name: string): Promise<{ id: string; name: string }[]> {
  // The API matches any name CONTAINING the text; only whole-name matches are kept.
  const found = await get(`campaign-tracker?status=all&limit=2000&search=${encodeURIComponent(name.trim().slice(0, 120))}`);
  return (found.rows as Rec[]).filter((r) => sameName(r.campaign_name, name)).map((r) => ({ id: r.campaign_id, name: r.campaign_name })).slice(0, 5);
}

const COLS = (first: { h: string; cell: (r: Rec) => React.ReactNode }) => [
  first,
  { h: "Spend", cell: (r: Rec) => inr(r.spend) },
  { h: "Sales (last click)", cell: (r: Rec) => inr(r.lc_revenue) },
  { h: "Orders (last click)", cell: (r: Rec) => num(r.lc_orders) },
  { h: "ROAS (last click)", cell: (r: Rec) => x2(ratio(r.lc_revenue, r.spend)) },
  { h: "New-customer sales", cell: (r: Rec) => inr(r.lc_new_revenue) },
  { h: "Sales (Meta-reported)", cell: (r: Rec) => inr(r.conv_value) },
  { h: "ROAS (Meta)", cell: (r: Rec) => x2(ratio(r.conv_value, r.spend)) },
  { h: "Sales (first click)", cell: (r: Rec) => inr(r.fc_revenue) },
  { h: "Impressions", cell: (r: Rec) => num(r.impressions) },
  { h: "Clicks", cell: (r: Rec) => num(r.clicks) },
];

/** A Meta campaign's spend and sales between two days, by day and by ad set. */
export function MetaCampaignResult({ name, from, to, tick }: { name: string; from: string; to: string; tick: number }) {
  const key = `${name}|${from}|${to}|${tick}`;
  const [state, setState] = useState<{ key: string; data?: Rec; message?: string } | null>(null);
  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const ids = (await findMeta(name)).map((m) => m.id);
        if (!ids.length) { if (live) setState({ key, message: `No Meta campaign is named exactly “${name}” any more.` }); return; }
        const data = await get(`campaign-tracker/analysis?campaign_ids=${ids.join(",")}&from_date=${from}&to_date=${to}`);
        if (live) setState({ key, data });
      } catch (e) { if (live) setState({ key, message: `Could not load the campaign: ${(e as Error).message}.` }); }
    })();
    return () => { live = false; };
  }, [key, name, from, to]);

  if (state?.key !== key) return <Skeleton className="h-64 w-full rounded-2xl" />;
  if (state.message) return <p role="alert" className="text-body-regular text-text-secondary">{state.message}</p>;
  const camps = (state.data?.campaigns ?? []) as Rec[];
  const quiet = (c: Rec) => !c.daily?.length && !c.adsets?.length;
  return (
    <div className="flex flex-col gap-8">
      {camps.length > 1 && <p className="text-body-regular text-text-secondary">{camps.length} Meta campaigns carry this exact name, in different ad accounts. Each is shown.</p>}
      {camps.map((c) => {
        const t = (c.totals ?? {}) as Rec;
        return (
          <div key={c.campaign_id} className="flex flex-col gap-4">
            <p className="flex flex-wrap items-center gap-2 text-body-regular text-text-secondary">
              <strong className="text-body-medium text-text-primary">{c.campaign_name}</strong>
              <Chip variant="subtle" color={c.status === "ACTIVE" ? "lime" : "neutral"}>{String(c.status ?? "unknown").toLowerCase()}</Chip>
              <span>{c.account_name}</span>
              {/* Meta stores budgets in paise. */}
              {c.daily_budget != null && <span>· {inr(c.daily_budget / 100)} a day</span>}
              <span>· {nice(from)} to {nice(to)}</span>
            </p>
            {quiet(c) ? <p className="text-body-regular text-text-tertiary">No spend and no sales in these dates.</p> : <>
              <Kpis items={[
                { label: "Spend", value: inr(t.spend) },
                { label: "Sales (last click)", value: inr(t.lc_revenue), note: `${num(t.lc_orders)} orders` },
                { label: "ROAS (last click)", value: x2(ratio(t.lc_revenue, t.spend)) },
                { label: "Sales (Meta-reported)", value: inr(t.conv_value), note: `${num(t.purchases)} purchases` },
                { label: "ROAS (Meta)", value: x2(ratio(t.conv_value, t.spend)) },
                { label: "New-customer sales", value: inr(t.lc_new_revenue), note: `${num(t.lc_new_orders)} orders` },
              ]} />
              <Block title="Day by day">
                <DataTable label={`${c.campaign_name} by day`} limit={45} rows={(c.daily ?? []) as Rec[]} cols={COLS({ h: "Day", cell: (r) => nice(r.day) })} />
              </Block>
              <Block title="By ad set">
                <DataTable label={`${c.campaign_name} by ad set`} limit={10} rows={[...((c.adsets ?? []) as Rec[])].sort((a, b) => b.spend - a.spend)}
                           cols={COLS({ h: "Ad set", cell: (r) => r.adset_name || "(no ad set)" })} />
              </Block>
            </>}
          </div>
        );
      })}
    </div>
  );
}
