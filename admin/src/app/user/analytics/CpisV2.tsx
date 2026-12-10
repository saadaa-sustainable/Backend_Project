"use client";

import { useEffect, useState } from "react";
import { fetchCpisV2, type CpisV2Campaign, type CpisV2Response } from "@/lib/api";
import { FieldLabel, Segmented } from "./SectionChrome";

const inr = (n: number | null) => (n === null ? "—" : "₹" + Math.round(n).toLocaleString("en-IN"));
const num = (n: number) => n.toLocaleString("en-IN");
const SLOT = { hero: "Hero · every week", A: "Rotation A · W1 + W3", B: "Rotation B · W2 + W4" } as const;

/** What to do about a campaign, in words: the gap is the recommendation. */
function action(c: CpisV2Campaign): string {
  if (!c.needed) return c.status;
  if (c.gap > 0) return `Make ${c.gap} more`;
  if (c.gap < 0) return `Pause the ${-c.gap} weakest under test`;
  return "On target";
}

// border-separate, not collapse: collapsed borders do not travel with a sticky cell.
const th = "sticky top-0 z-10 whitespace-nowrap border-b border-r border-border-primary bg-bg-surface px-3 py-2 text-[10px] font-semibold uppercase tracking-[0.07em] text-text-tertiary";
const td = "whitespace-nowrap border-b border-r border-border-primary px-3 py-2 tabular-nums";
/** The Campaign column stays put while the rest scrolls sideways. */
const pin = "sticky left-0 z-[5] bg-bg-white";
/** The totals row stays at the bottom of the scroll box. */
const foot = "sticky bottom-0 z-[6] border-t bg-bg-surface";

export function CpisV2() {
  const [data, setData] = useState<CpisV2Response | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [rulesOpen, setRulesOpen] = useState(false);
  const [show, setShow] = useState("all");
  const [month, setMonth] = useState<string | undefined>(undefined);
  useEffect(() => {
    fetchCpisV2(month).then(setData).catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, [month]);

  if (error) return <div className="p-4 text-[13px] text-error-text">Could not load CPIS v2: {error}</div>;
  if (!data) return <div className="p-4 text-[13px] text-text-tertiary">Loading…</div>;

  const { skus } = data;
  const isActive = (c: CpisV2Campaign) => c.meta_status === "ACTIVE";
  const campaigns = data.campaigns.filter((c) =>
    show === "all" ? true : show === "active" ? isActive(c) : !isActive(c));
  const count = (f: (c: CpisV2Campaign) => boolean) => data.campaigns.filter(f).length;
  const sum = (f: (c: CpisV2Campaign) => number) => campaigns.reduce((a, c) => a + f(c), 0);
  const byWeek = [0, 1, 2, 3].map((i) => data.campaigns.reduce((a, c) => a + c.weeks[i], 0));
  const weekLabel = (i: number) => {
    const d = new Date(data.week_starts[i] + "T00:00:00");
    return `W${i + 1} · ${d.toLocaleDateString("en-IN", { day: "numeric", month: "short" })}`;
  };
  // Creative tiles cover the plan's campaigns; the budget tile covers every active campaign.
  // The totals row follows the Show filter; the tiles cover every campaign.
  const shownWeek = [0, 1, 2, 3].map((i) => campaigns.reduce((a, c) => a + c.weeks[i], 0));
  const planSum = (f: (c: CpisV2Campaign) => number) => data.campaigns.reduce((a, c) => a + f(c), 0);
  const tiles: [string, string, string][] = [
    ["Creatives needed", num(planSum((c) => c.needed)), "across all active campaigns"],
    ["Live now", num(planSum((c) => c.live_now)), `≥ ₹100 spend, ${data.live_from} to ${data.live_to}`],
    ["Under test", num(planSum((c) => c.under_test_new + c.under_test_old)),
      `${num(planSum((c) => c.under_test_new))} new · ${num(planSum((c) => c.under_test_old))} old · ${num(planSum((c) => c.judged))} judged`],
    ["To make", num(planSum((c) => Math.max(c.gap, 0))), "campaigns short of creatives"],
    ["To pause", num(planSum((c) => Math.max(-c.gap, 0))), "campaigns over their number"],
    ["New creatives, 4 weeks", num(byWeek.reduce((a, b) => a + b, 0)), byWeek.join(" / ")],
    ["Daily budget · active", inr(data.campaigns.reduce((a, c) => a + (isActive(c) ? c.daily_budget : 0), 0)),
      `${count(isActive)} active · ${count((c) => !isActive(c))} paused campaigns`],
  ];

  return (
    <div className="flex flex-col gap-4">
      {/* The section's own header markup, so the (i) can sit beside the title. */}
      <div className="flex items-center gap-2 border-b border-border-primary pb-2.5">
        <h2 className="m-0 text-[18px] font-semibold tracking-[-0.02em] text-text-primary">CPIS v2 · creatives to make</h2>
        <span className="relative inline-block">
          <button
            type="button"
            aria-label="How the numbers are made"
            aria-expanded={rulesOpen}
            onClick={() => setRulesOpen((v) => !v)}
            className={`inline-flex h-[18px] w-[18px] items-center justify-center rounded-full border text-[11px] font-semibold leading-none ${
              rulesOpen ? "border-text-primary bg-text-primary text-bg-white" : "border-text-tertiary bg-bg-white text-text-primary"
            }`}
          >
            i
          </button>
          {rulesOpen && (
            <>
              {/* Click-away: anywhere outside closes it. */}
              <div className="fixed inset-0 z-30" onClick={() => setRulesOpen(false)} />
              <div role="dialog" aria-label="How the numbers are made"
                   className="absolute left-0 top-7 z-40 w-[min(46rem,80vw)] border border-border-primary bg-bg-white px-4 py-3 text-[12px] font-normal leading-relaxed text-text-secondary shadow-lg">
                <FieldLabel className="mb-1.5">How the numbers are made</FieldLabel>
<div><b>Weekly budget</b> = daily budget × 7. <b>Cost to judge one creative</b> = 50,000 impressions at the campaign’s own CPM.</div>
                <div><b>Needed</b> = weekly budget ÷ cost per creative, rounded down, between 3 and 50; 0 when the campaign is paused, spent less in the last 7 days than it costs to judge one creative, or no SKU passes the stock rule. Every campaign is judged; one with no SKU list is judged on its budget alone.</div>
                <div><b>Live now</b> = creatives with at least ₹100 spend in the last 7 days.</div>
                <div><b>Judged</b> = 50,000 or more lifetime impressions across every ad that carried the creative. <b>Under test</b> = below that: <b>new</b> when its first ad is within the last 30 days, <b>old</b> otherwise.</div>
                <div><b>Gap</b> = needed − under test. A judged creative no longer needs judging, so it does not count against the campaign’s number.</div>
                <div><b>New each week</b> = 25% of needed, plus half of a positive gap in W1 and W2. Every scheduled SKU gets at least 1, heroes at least 2, the rest by 30-day turnover share.</div>
                <div><b>Weeks</b> = W1 to W4 are the first four Mondays of the plan month. The plan moves to the next month by itself on that month’s first Monday; “next” shows it early, worked out on today’s figures.</div>
        <div><b>SKU eligibility</b> = in-stock rate above 65%; heroes are kept even below it.</div>
              </div>
            </>
          )}
        </span>
      </div>

      <div className="grid grid-cols-2 gap-2 md:grid-cols-3 lg:grid-cols-7">
        {tiles.map(([label, value, sub]) => (
          <div key={label} className="border border-border-primary bg-bg-white px-3 py-2.5">
            <div className="text-[10px] font-semibold uppercase tracking-[0.07em] text-text-tertiary">{label}</div>
            <div className="mt-1 text-[22px] font-medium leading-none tabular-nums text-text-primary">{value}</div>
            <div className="mt-1.5 text-[11px] text-text-tertiary">{sub}</div>
          </div>
        ))}
      </div>

      <div>
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
          {/* Same source colours as the Landing Pages tables: Meta blue, Shopify green. */}
          <div className="flex flex-wrap items-center gap-2 text-[10px] font-semibold uppercase tracking-[0.08em]">
            <span className="text-text-primary">Campaigns and the new creatives to make</span>
            <span className="border border-blue-500/30 bg-blue-500/10 px-2 py-0.5 text-info-text" title="From Meta Ads">
              CPM from {data.cpm_from} to {data.cpm_to}
            </span>
            <span className="border border-green-500/30 bg-green-500/10 px-2 py-0.5 text-success-text" title="From Shopify inventory">
              Stock as of {data.stock_as_of ?? "—"}
            </span>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <FieldLabel className="!inline">Plan month</FieldLabel>
            <Segmented
              options={data.plan_months.map((m, i) => ({
                value: m,
                label: new Date(m + "-01T00:00:00").toLocaleDateString("en-IN", { month: "short", year: "numeric" })
                  + (i === 0 ? " · current" : " · next"),
              }))}
              value={data.plan_month}
              onChange={setMonth}
            />
            <FieldLabel className="!inline ml-2">Show</FieldLabel>
            <Segmented
              options={[
                { value: "all", label: `All ${data.campaigns.length}` },
                { value: "active", label: `Active ${count(isActive)}` },
                { value: "paused", label: `Paused ${count((c) => !isActive(c))}` },
              ]}
              value={show}
              onChange={setShow}
            />
          </div>
        </div>
        {/* One box that scrolls both ways, so the page itself never moves sideways. */}
        <div className="max-h-[72vh] overflow-auto overscroll-contain border-l border-t border-border-primary">
          <table className="w-full border-separate border-spacing-0 bg-bg-white text-[12.5px]">
            <thead>
              <tr>
                <th className={`${th} left-0 z-20 text-left`}>Campaign</th>
                <th className={`${th} text-left`}>Campaign name</th>
                <th className={`${th} text-left`}>Account</th>
                <th className={`${th} text-left`}>Status</th>
                {["Daily budget", "Weekly budget", "Spend · 7 days", "CPM", "Cost / creative", "Needed", "Live now", "Under test · new",
                  "Under test · old", "Judged (50K+)", "Gap"].map((h) => (
                  <th key={h} className={`${th} text-right`}>{h}</th>
                ))}
                <th className={`${th} text-left`}>Recommendation</th>
                <th className={`${th} text-left`}>SKU</th>
                <th className={`${th} text-left`}>Schedule</th>
                <th className={`${th} text-right`}>In-stock rate</th>
                <th className={`${th} text-right`}>Stock (pcs)</th>
                <th className={`${th} text-right`}>Live creatives</th>
                {[0, 1, 2, 3].map((i) => <th key={i} className={`${th} text-right`}>{weekLabel(i)}</th>)}
                <th className={`${th} text-right`}>Total</th>
              </tr>
            </thead>
            <tbody>
              {campaigns.flatMap((c) => {
                const own = skus.filter((s) => s.campaign_id === c.campaign_id);
                const span = Math.max(own.length, 1);
                // Campaign cells once, spanning the campaign's SKU rows; their text
                // sticks under the header so a tall campaign never shows blank cells.
                const head = (
                  <>
                    <td rowSpan={span} className={`${td} ${pin} text-left align-top`} title={c.campaign_name ?? c.campaign_id}><div className="sticky top-10">
                      <div className="max-w-[230px] truncate font-medium text-text-primary">{c.label}</div>
                      {c.note && <div className="text-[11px] text-text-tertiary">{c.note}</div>}
                    </div></td>
                    <td rowSpan={span} className={`${td} text-left align-top text-text-secondary`} title={c.campaign_id}><div className="sticky top-10">{c.campaign_name ?? "—"}</div></td>
                    <td rowSpan={span} className={`${td} text-left align-top text-text-secondary`}><div className="sticky top-10">{c.account_name ?? "—"}</div></td>
                    <td rowSpan={span} className={`${td} text-left align-top`}>
                      <div className={`sticky top-10 ${isActive(c) ? "font-medium text-success-text" : "text-text-tertiary"}`}>
                        {isActive(c) ? "● Active" : "○ " + (c.meta_status ? c.meta_status[0] + c.meta_status.slice(1).toLowerCase() : "Unknown")}
                      </div>
                    </td>
                    <td rowSpan={span} className={`${td} text-right align-top`}><div className="sticky top-10">{inr(c.daily_budget)}</div></td>
                    <td rowSpan={span} className={`${td} text-right align-top`}><div className="sticky top-10">{inr(c.weekly_budget)}</div></td>
                    <td rowSpan={span} className={`${td} text-right align-top`}><div className="sticky top-10">{inr(c.spend_7d)}</div></td>
                    <td rowSpan={span} className={`${td} text-right align-top`}><div className="sticky top-10">{c.cpm === null ? "—" : "₹" + c.cpm.toFixed(2)}</div></td>
                    <td rowSpan={span} className={`${td} text-right align-top`}><div className="sticky top-10">{inr(c.cost_per_creative)}</div></td>
                    <td rowSpan={span} className={`${td} text-right align-top font-semibold`}><div className="sticky top-10">{c.needed}</div></td>
                    <td rowSpan={span} className={`${td} text-right align-top`}><div className="sticky top-10">{c.live_now}</div></td>
                    <td rowSpan={span} className={`${td} text-right align-top`}><div className="sticky top-10">{c.under_test_new}</div></td>
                    <td rowSpan={span} className={`${td} text-right align-top`}><div className="sticky top-10">{c.under_test_old}</div></td>
                    <td rowSpan={span} className={`${td} text-right align-top text-text-tertiary`}><div className="sticky top-10">{c.judged}</div></td>
                    <td rowSpan={span} className={`${td} text-right align-top font-semibold`}><div className="sticky top-10">{c.needed ? (c.gap > 0 ? `+${c.gap}` : c.gap) : "—"}</div></td>
                    <td rowSpan={span} className={`${td} text-left align-top`}><div className="sticky top-10">
                      <span className={c.needed && c.gap > 0 ? "font-semibold text-text-primary" : "text-text-secondary"}>{action(c)}</span>
                      {c.needed > 0 && c.status !== "Active" && <span className="text-text-tertiary"> · {c.status}</span>}
                    </div></td>
                  </>
                );
                if (!own.length) {
                  return [
                    <tr key={c.campaign_id}>
                      {head}
                      <td className={`${td} text-left text-text-tertiary`} colSpan={5}>No SKU list · numbers are for the campaign</td>
                      {c.weeks.map((w, i) => (
                        <td key={i} className={`${td} text-right ${w ? "font-semibold" : "text-text-tertiary"}`}>{w || "·"}</td>
                      ))}
                      <td className={`${td} text-right font-semibold`}>{c.weeks.reduce((a, b) => a + b, 0)}</td>
                    </tr>,
                  ];
                }
                return own.map((s, n) => (
                  <tr key={c.campaign_id + s.master_sku}>
                    {n === 0 && head}
                    <td className={`${td} text-left ${s.eligible ? "" : "text-text-tertiary"}`}>
                      <div className="font-medium">{s.master_sku}</div>
                      {s.product_name && <div className="text-[11px] text-text-tertiary">{s.product_name}</div>}
                    </td>
                    <td className={`${td} text-left ${s.eligible ? "" : "text-text-tertiary"}`}>
                      {SLOT[s.slot]}
                      {!s.eligible && <div className="text-[11px]">Skipped · stock at or below 65%</div>}
                    </td>
                    <td className={`${td} text-right`}>{s.stock_rate === null ? "—" : s.stock_rate.toFixed(1) + "%"}</td>
                    <td className={`${td} text-right`}>{num(s.stock_units)}</td>
                    <td className={`${td} text-right`}>{s.live_creatives}</td>
                    {s.weeks.map((w, i) => (
                      <td key={i} className={`${td} text-right ${w ? "font-semibold" : "text-text-tertiary"}`}>{w || "·"}</td>
                    ))}
                    <td className={`${td} text-right font-semibold`}>{s.total}</td>
                  </tr>
                ));
              })}
              <tr className="bg-bg-surface font-semibold">
                <td className={`${td} sticky bottom-0 left-0 z-20 border-t bg-bg-surface text-left`}>Total · active campaigns</td>
                <td className={`${td} ${foot}`} colSpan={3} />
                <td className={`${td} ${foot} text-right`}>{inr(sum((c) => (isActive(c) ? c.daily_budget : 0)))}</td>
                <td className={`${td} ${foot} text-right`}>{inr(sum((c) => (isActive(c) ? c.weekly_budget : 0)))}</td>
                <td className={`${td} ${foot} text-right`}>{inr(sum((c) => (isActive(c) ? c.spend_7d : 0)))}</td>
                <td className={`${td} ${foot}`} colSpan={2} />
                <td className={`${td} ${foot} text-right`}>{sum((c) => c.needed)}</td>
                <td className={`${td} ${foot} text-right`}>{sum((c) => c.live_now)}</td>
                <td className={`${td} ${foot} text-right`}>{sum((c) => c.under_test_new)}</td>
                <td className={`${td} ${foot} text-right`}>{sum((c) => c.under_test_old)}</td>
                <td className={`${td} ${foot} text-right`}>{sum((c) => c.judged)}</td>
                <td className={`${td} ${foot}`} colSpan={7} />
                {shownWeek.map((w, i) => <td key={i} className={`${td} ${foot} text-right`}>{w}</td>)}
                <td className={`${td} ${foot} text-right`}>{shownWeek.reduce((a, b) => a + b, 0)}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

    </div>
  );
}
