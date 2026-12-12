"use client";

import { useState } from "react";
import { parseDate } from "@internationalized/date";
import {
  RiArchiveLine, RiBookOpenLine, RiCoinLine, RiFileLine, RiFlagLine, RiGroupLine, RiLineChartLine, RiMegaphoneLine,
  RiPriceTag3Line, RiRefreshLine, RiStackLine, RiTimeLine, RiWalletLine, type RemixiconComponentType,
} from "@remixicon/react";

import { Chip } from "@/components/base/badges/chip";
import { Button } from "@/components/base/buttons/button";
import { DatePicker } from "@/components/base/date-picker/date-picker";
import { HourlySection } from "@/components/tracker/hourly";
import {
  AudienceSection, BudgetSection, CampaignsSection, CoinsSection, InventorySection, LandingAdsSection,
  LandingPagesSection, OffersSection, QuantitySection, SourcesSection,
} from "@/components/tracker/sections";
import { PnlSection } from "@/components/tracker/pnl";
import { useApi } from "@/lib/tracker";
import { cx } from "@/utils/cx";

type Section = (p: { day: string | null; tick: number }) => React.ReactNode;
type Item = { id: string; label: string; icon: RemixiconComponentType; dated: boolean; render: Section };
// The live tracker's sections, grouped for the side navigation. `dated` = the day picker applies.
const NAV: { group: string; items: Item[] }[] = [
  { group: "Sales", items: [
    { id: "tracker", label: "Hourly Tracker", icon: RiTimeLine, dated: true, render: (p) => <HourlySection {...p} /> },
    { id: "pnl", label: "Live P&L", icon: RiLineChartLine, dated: true, render: (p) => <PnlSection {...p} /> },
    { id: "quantity", label: "Quantity", icon: RiStackLine, dated: true, render: (p) => <QuantitySection {...p} /> },
    { id: "campaigns", label: "Campaigns", icon: RiFlagLine, dated: false, render: (p) => <CampaignsSection {...p} /> },
  ] },
  { group: "Marketing", items: [
    { id: "offers", label: "Offers", icon: RiPriceTag3Line, dated: false, render: (p) => <OffersSection {...p} /> },
    { id: "audience", label: "Audience", icon: RiGroupLine, dated: true, render: (p) => <AudienceSection {...p} /> },
    { id: "budget", label: "Budget Board", icon: RiWalletLine, dated: true, render: (p) => <BudgetSection {...p} /> },
  ] },
  { group: "Landing pages", items: [
    { id: "pages", label: "By page", icon: RiFileLine, dated: true, render: (p) => <LandingPagesSection {...p} /> },
    { id: "ads", label: "By ad", icon: RiMegaphoneLine, dated: true, render: (p) => <LandingAdsSection {...p} /> },
  ] },
  { group: "Operations", items: [
    { id: "inventory", label: "Inventory", icon: RiArchiveLine, dated: false, render: (p) => <InventorySection {...p} /> },
    { id: "coins", label: "Coin Orders", icon: RiCoinLine, dated: false, render: (p) => <CoinsSection {...p} /> },
  ] },
  { group: "Reference", items: [
    { id: "sources", label: "Sources", icon: RiBookOpenLine, dated: false, render: (p) => <SourcesSection {...p} /> },
  ] },
];
const ITEMS = NAV.flatMap((g) => g.items);

export default function TrackerDraft() {
  const [day, setDay] = useState<string | null>(null); // null = today, as the API decides
  const [tick, setTick] = useState(0);
  const [tab, setTab] = useState("tracker");
  // Only for the calendar's limits and the day "today" resolves to.
  const meta = useApi("hourly-tracker?compare=false", 0).data;
  const current = ITEMS.find((s) => s.id === tab) ?? ITEMS[0];

  return (
    <div className="flex min-h-screen flex-col md:flex-row">
      {/* A grey rail of grouped links; the open page is the one white row. */}
      <nav aria-label="Tracker sections"
           className="flex shrink-0 gap-1 overflow-x-auto bg-background-secondary-default p-3 md:sticky md:top-0 md:h-screen md:w-60 md:flex-col md:gap-4 md:overflow-y-auto md:border-e md:border-border-table">
        <div className="hidden items-center gap-2 px-2 pt-1 md:flex">
          <p className="text-body-medium text-text-primary">Live Tracker</p>
          <Chip variant="subtle" color="blue">Draft</Chip>
        </div>
        {NAV.map((g) => (
          <div key={g.group} className="flex gap-1 md:flex-col md:gap-0.5">
            <p className="hidden px-2 pb-1 text-caption-1-medium text-text-tertiary md:block">{g.group}</p>
            {g.items.map((s) => {
              const on = s.id === tab;
              return (
                <button key={s.id} type="button" aria-current={on ? "page" : undefined} onClick={() => setTab(s.id)}
                        className={cx(
                          "flex h-8 shrink-0 cursor-pointer items-center gap-2 rounded-lg px-2 text-start text-body-2-medium whitespace-nowrap outline-none focus-visible:ring-2 focus-visible:ring-border-focus",
                          on ? "bg-background-full text-text-primary shadow-xs" : "text-text-secondary hover:bg-background-secondary-hover",
                        )}>
                  <s.icon className={cx("size-4 shrink-0", on ? "text-text-primary" : "text-text-tertiary")} aria-hidden />
                  {s.label}
                </button>
              );
            })}
          </div>
        ))}
      </nav>

      <main className="flex min-w-0 flex-1 flex-col gap-6 p-6">
        <header className="flex flex-wrap items-center justify-between gap-4">
          <h1 className="text-title-2-medium text-text-primary">{current.label}</h1>
          <div className="flex flex-wrap items-center gap-2">
            {!current.dated && <p className="text-body-2-medium text-text-tertiary">This section has its own dates</p>}
            <DatePicker
              aria-label="Day"
              isDisabled={!current.dated}
              value={parseDate(day ?? meta?.today?.day ?? new Date().toISOString().slice(0, 10))}
              minValue={meta?.first_day ? parseDate(meta.first_day) : undefined}
              maxValue={meta?.last_day ? parseDate(meta.last_day) : undefined}
              onChange={(v) => v && setDay(v.toString())}
            />
            <Button variant="secondary" size="small" leadingIcon={RiRefreshLine} onClick={() => setTick((n) => n + 1)}>Refresh</Button>
          </div>
        </header>
        {current.render({ day, tick })}
      </main>
    </div>
  );
}
