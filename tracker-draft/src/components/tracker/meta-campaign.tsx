"use client";

import { useState } from "react";
import { parseDate } from "@internationalized/date";
import { RiSearchLine } from "@remixicon/react";
import { Chip } from "@/components/base/badges/chip";
import { Button } from "@/components/base/buttons/button";
import { DateRangePicker } from "@/components/base/date-picker/date-range-picker";
import { InputBase } from "@/components/base/input/input";
import { Skeleton } from "@/components/base/skeleton/skeleton";
import { Block, DataTable, Kpis } from "@/components/tracker/kit";
import { inr, nice, num, ratio, x2, type Rec } from "@/lib/tracker";

/** The whole name, ignoring case and outer spaces. A part of a name is not a match. */
export const sameName = (a: string, b: string) => a.trim().toLowerCase() === b.trim().toLowerCase();
console.assert(sameName(" ncp+ct ", "NCP+CT") && !sameName("NCP", "NCP+CT"), "sameName");

const get = (path: string) => fetch(`/api/tracker/${path}`).then((r) => (r.ok ? r.json() : Promise.reject(new Error(`the tracker API answered ${r.status}`))));
const ist = (daysAgo: number) => new Date(Date.now() + 5.5 * 3600_000 - daysAgo * 86_400_000).toISOString().slice(0, 10);

/** One Meta campaign, found by its exact name, with its spend and sales over the chosen dates. */
export function MetaCampaignSearch() {
  const [name, setName] = useState("");
  // Meta lands a day in arrears, so the default window ends yesterday.
  const [span, setSpan] = useState({ start: ist(7), end: ist(1) });
  const [state, setState] = useState<{ loading?: boolean; message?: string; data?: Rec }>({});

  const search = async () => {
    const q = name.trim();
    if (!q) return setState({ message: "Type the full name of a Meta campaign." });
    setState({ loading: true });
    try {
      // The API matches any name CONTAINING the text; only whole-name matches are kept.
      const found = await get(`campaign-tracker?status=all&limit=2000&search=${encodeURIComponent(q.slice(0, 120))}`);
      const ids = (found.rows as Rec[]).filter((r) => sameName(r.campaign_name, q)).map((r) => r.campaign_id).slice(0, 5);
      if (!ids.length) return setState({ message: `No Meta campaign is named exactly “${q}”. The whole name has to match; upper and lower case do not matter.` });
      setState({ data: await get(`campaign-tracker/analysis?campaign_ids=${ids.join(",")}&from_date=${span.start}&to_date=${span.end}`) });
    } catch (e) { setState({ message: `Could not search: ${(e as Error).message}.` }); }
  };

  const rows = (list: Rec[], first: { h: string; cell: (r: Rec) => React.ReactNode }) => [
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

  return (
    <Block title="Find a Meta campaign" note="Type the campaign's full name as it is in Meta, pick the dates, and see its spend and sales for those dates.">
      <form className="flex flex-wrap items-center gap-2" onSubmit={(e) => { e.preventDefault(); search(); }}>
        <InputBase size="small" type="search" aria-label="Meta campaign name" placeholder="Exact Meta campaign name" leadingIcon={RiSearchLine}
                   fieldClassName="w-full max-w-[460px]" value={name} onChange={(e) => setName(e.target.value)} />
        <DateRangePicker aria-label="Dates" value={{ start: parseDate(span.start), end: parseDate(span.end) }}
                         onChange={(v) => v && setSpan({ start: v.start.toString(), end: v.end.toString() })} />
        <Button type="submit" variant="primary" size="small" disabled={state.loading}>Search</Button>
      </form>
      {state.message && <p role="alert" className="text-body-regular text-text-secondary">{state.message}</p>}
      {state.loading && <Skeleton className="h-40 w-full rounded-2xl" />}
      {((state.data?.campaigns ?? []) as Rec[]).map((c) => {
        const t = (c.totals ?? {}) as Rec;
        return (
          <div key={c.campaign_id} className="flex flex-col gap-4">
            <p className="flex flex-wrap items-center gap-2 text-body-regular text-text-secondary">
              <strong className="text-body-medium text-text-primary">{c.campaign_name}</strong>
              <Chip variant="subtle" color={c.status === "ACTIVE" ? "lime" : "neutral"}>{String(c.status ?? "unknown").toLowerCase()}</Chip>
              <span>{c.account_name}</span>
              {/* Meta stores budgets in paise. */}
              {c.daily_budget != null && <span>· {inr(c.daily_budget / 100)} a day</span>}
              <span>· {nice(state.data!.from_date)} to {nice(state.data!.to_date)}</span>
            </p>
            <Kpis items={[
              { label: "Spend", value: inr(t.spend) },
              { label: "Sales (last click)", value: inr(t.lc_revenue), note: `${num(t.lc_orders)} orders` },
              { label: "ROAS (last click)", value: x2(ratio(t.lc_revenue, t.spend)) },
              { label: "Sales (Meta-reported)", value: inr(t.conv_value), note: `${num(t.purchases)} purchases` },
              { label: "ROAS (Meta)", value: x2(ratio(t.conv_value, t.spend)) },
              { label: "New-customer sales", value: inr(t.lc_new_revenue), note: `${num(t.lc_new_orders)} orders` },
            ]} />
            <DataTable label={`${c.campaign_name} by day`} limit={31} rows={(c.daily ?? []) as Rec[]} cols={rows(c.daily, { h: "Day", cell: (r) => nice(r.day) })} />
            <DataTable label={`${c.campaign_name} by ad set`} limit={10} rows={[...((c.adsets ?? []) as Rec[])].sort((a, b) => b.spend - a.spend)}
                       cols={rows(c.adsets, { h: "Ad set", cell: (r) => r.adset_name })} />
          </div>
        );
      })}
    </Block>
  );
}
