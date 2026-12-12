"use client";

import { useState } from "react";
import { parseDate } from "@internationalized/date";
import { RiRefreshLine } from "@remixicon/react";

import { Chip } from "@/components/base/badges/chip";
import { Button } from "@/components/base/buttons/button";
import { DatePicker } from "@/components/base/date-picker/date-picker";
import { Tab, TabList, TabPanel, Tabs } from "@/components/base/tabs/tabs";
import { HourlySection } from "@/components/tracker/hourly";
import {
  AudienceSection, BudgetSection, CampaignsSection, CoinsSection, InventorySection, LandingAdsSection,
  LandingPagesSection, OffersSection, PnlSection, QuantitySection, SourcesSection,
} from "@/components/tracker/sections";
import { useApi } from "@/lib/tracker";

type Section = (p: { day: string | null; tick: number }) => React.ReactNode;
// The live tracker's tabs, in its order. `dated` = the day picker applies.
const SECTIONS: { id: string; label: string; dated: boolean; render: Section }[] = [
  { id: "tracker", label: "Hourly Tracker", dated: true, render: (p) => <HourlySection {...p} /> },
  { id: "pnl", label: "Live P&L", dated: true, render: (p) => <PnlSection {...p} /> },
  { id: "quantity", label: "Quantity", dated: true, render: (p) => <QuantitySection {...p} /> },
  { id: "campaigns", label: "Campaigns", dated: false, render: (p) => <CampaignsSection {...p} /> },
  { id: "offers", label: "Offers", dated: false, render: (p) => <OffersSection {...p} /> },
  { id: "audience", label: "Audience", dated: true, render: (p) => <AudienceSection {...p} /> },
  { id: "budget", label: "Budget Board", dated: true, render: (p) => <BudgetSection {...p} /> },
  { id: "inventory", label: "Inventory", dated: false, render: (p) => <InventorySection {...p} /> },
  { id: "coins", label: "Coin Orders", dated: false, render: (p) => <CoinsSection {...p} /> },
  { id: "pages", label: "Landing · by page", dated: true, render: (p) => <LandingPagesSection {...p} /> },
  { id: "ads", label: "Landing · by ad", dated: true, render: (p) => <LandingAdsSection {...p} /> },
  { id: "sources", label: "Sources", dated: false, render: (p) => <SourcesSection {...p} /> },
];

export default function TrackerDraft() {
  const [day, setDay] = useState<string | null>(null); // null = today, as the API decides
  const [tick, setTick] = useState(0);
  const [tab, setTab] = useState("tracker");
  // Only for the calendar's limits and the day "today" resolves to.
  const meta = useApi("hourly-tracker?compare=false", 0).data;
  const dated = SECTIONS.find((s) => s.id === tab)?.dated;

  return (
    <main className="mx-auto flex w-full max-w-[1500px] flex-col gap-6 p-6">
      <header className="flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <h1 className="text-title-2-medium text-text-primary">Live Tracker</h1>
          <Chip variant="subtle" color="blue">BoardUI draft</Chip>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {!dated && <p className="text-body-2-medium text-text-tertiary">This section has its own dates</p>}
          <DatePicker
            aria-label="Day"
            isDisabled={!dated}
            value={parseDate(day ?? meta?.today?.day ?? new Date().toISOString().slice(0, 10))}
            minValue={meta?.first_day ? parseDate(meta.first_day) : undefined}
            maxValue={meta?.last_day ? parseDate(meta.last_day) : undefined}
            onChange={(v) => v && setDay(v.toString())}
          />
          <Button variant="secondary" size="small" leadingIcon={RiRefreshLine} onClick={() => setTick((n) => n + 1)}>Refresh</Button>
        </div>
      </header>

      <Tabs selectedKey={tab} onSelectionChange={(k) => setTab(String(k))} className="flex flex-col gap-6">
        <div className="overflow-x-auto">
          <TabList aria-label="Tracker sections">
            {SECTIONS.map((s) => <Tab key={s.id} id={s.id}>{s.label}</Tab>)}
          </TabList>
        </div>
        {SECTIONS.map((s) => <TabPanel key={s.id} id={s.id}>{s.render({ day, tick })}</TabPanel>)}
      </Tabs>
    </main>
  );
}
