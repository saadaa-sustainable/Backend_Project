"use client";

import { useState, type ReactNode } from "react";
import { BookOpenIcon, BoxesIcon, ClockIcon, CoinsIcon, FileTextIcon, FlagIcon, LineChartIcon, MegaphoneIcon, PackageIcon, RefreshCwIcon, TagIcon, UsersIcon, WalletIcon, type LucideIcon } from "lucide-react";

import { CampaignsSection } from "@/components/tracker/campaigns";
import { HourlySection } from "@/components/tracker/hourly";
import { DateRange, Pick, type Range } from "@/components/tracker/kit";
import { PnlSection } from "@/components/tracker/pnl";
import { AudienceSection, BudgetSection, CoinsSection, InventorySection, LandingAdsSection, LandingPagesSection, OffersSection, QuantitySection, SourcesSection } from "@/components/tracker/sections";
import { Badge } from "@/components/reui/badge";
import { Button } from "@/components/ui/button";
import { Sidebar, SidebarContent, SidebarGroup, SidebarGroupContent, SidebarGroupLabel, SidebarHeader, SidebarInset, SidebarMenu, SidebarMenuButton, SidebarMenuItem, SidebarProvider, SidebarRail, SidebarTrigger } from "@/components/ui/sidebar";
import type { Win } from "@/lib/tracker";

type Open = (tab: "tracker" | "pnl", first: string, last: string) => void;
/** `dated` sections follow the header's period and comparison; the rest keep their own dates. */
type Item = { id: string; label: string; icon: LucideIcon; dated: boolean; render: (w: Win, open: Open, refresh: () => void) => ReactNode };
const NAV: { group: string; items: Item[] }[] = [
  { group: "Sales", items: [
    { id: "tracker", label: "Hourly Tracker", icon: ClockIcon, dated: true, render: (w, _, refresh) => <HourlySection win={w} onRefresh={refresh} /> },
    { id: "pnl", label: "Live P&L", icon: LineChartIcon, dated: true, render: (w) => <PnlSection {...w} /> },
    { id: "quantity", label: "Quantity", icon: BoxesIcon, dated: true, render: (w) => <QuantitySection {...w} /> },
    { id: "campaigns", label: "Campaigns", icon: FlagIcon, dated: false, render: (w, open) => <CampaignsSection {...w} open={open} /> },
  ] },
  { group: "Marketing", items: [
    { id: "offers", label: "Offers", icon: TagIcon, dated: false, render: (w) => <OffersSection {...w} /> },
    { id: "audience", label: "Audience", icon: UsersIcon, dated: true, render: (w) => <AudienceSection {...w} /> },
    { id: "budget", label: "Budget Board", icon: WalletIcon, dated: true, render: (w) => <BudgetSection {...w} /> },
  ] },
  { group: "Landing pages", items: [
    { id: "pages", label: "By page", icon: FileTextIcon, dated: true, render: (w) => <LandingPagesSection {...w} /> },
    { id: "ads", label: "By ad", icon: MegaphoneIcon, dated: true, render: (w) => <LandingAdsSection {...w} /> },
  ] },
  { group: "Operations", items: [
    { id: "inventory", label: "Inventory", icon: PackageIcon, dated: false, render: (w) => <InventorySection {...w} /> },
    { id: "coins", label: "Coin Orders", icon: CoinsIcon, dated: false, render: (w) => <CoinsSection {...w} /> },
  ] },
  { group: "Reference", items: [
    { id: "sources", label: "Sources", icon: BookOpenIcon, dated: false, render: (w) => <SourcesSection {...w} /> },
  ] },
];
const ITEMS = NAV.flatMap((g) => g.items);
const istToday = () => new Date(Date.now() + 5.5 * 3600_000).toISOString().slice(0, 10);
const shift = (iso: string, days: number) => new Date(Date.parse(iso) + days * 86_400_000).toISOString().slice(0, 10);

export default function Page() {
  const [tab, setTab] = useState("tracker");
  const [period, setPeriod] = useState<Range | null>(null); // null = today, as the API decides
  const [cmpMode, setCmpMode] = useState<"prev" | "week" | "custom" | "none">("prev");
  const [cmpRange, setCmpRange] = useState<Range | null>(null);
  const [tick, setTick] = useState(0);
  const current = ITEMS.find((s) => s.id === tab) ?? ITEMS[0];
  const refresh = () => setTick((n) => n + 1);

  const today = istToday();
  const shown = period ?? { start: today, end: today };
  const wide = shown.start !== shown.end;
  // "Previous" is the API's own default, so nothing is sent for it.
  const cmp = cmpMode === "none" ? "&compare=false"
    : cmpMode === "week" ? `&compare_to=${shift(shown.end, -7)}${wide ? `&compare_from=${shift(shown.start, -7)}` : ""}`
    : cmpMode === "custom" && cmpRange ? `&compare_to=${cmpRange.end}${cmpRange.start !== cmpRange.end ? `&compare_from=${cmpRange.start}` : ""}`
    : "";
  const win: Win = { day: period ? period.end : null, from: period && wide ? period.start : null, cmp, tick };

  return (
    <SidebarProvider>
      <Sidebar collapsible="icon">
        <SidebarHeader>
          <div className="flex items-center gap-2 px-2 py-1 group-data-[collapsible=icon]:hidden">
            <span className="text-sm font-semibold tracking-tight">Live Tracker</span>
            <Badge variant="info-light" size="sm">ReUI draft</Badge>
          </div>
        </SidebarHeader>
        <SidebarContent>
          {NAV.map((g) => (
            <SidebarGroup key={g.group}>
              <SidebarGroupLabel>{g.group}</SidebarGroupLabel>
              <SidebarGroupContent>
                <SidebarMenu>
                  {g.items.map((s) => (
                    <SidebarMenuItem key={s.id}>
                      <SidebarMenuButton isActive={s.id === tab} tooltip={s.label} onClick={() => setTab(s.id)}>
                        <s.icon aria-hidden="true" /><span>{s.label}</span>
                      </SidebarMenuButton>
                    </SidebarMenuItem>
                  ))}
                </SidebarMenu>
              </SidebarGroupContent>
            </SidebarGroup>
          ))}
        </SidebarContent>
        <SidebarRail />
      </Sidebar>
      <SidebarInset className="min-w-0">
        <header className="flex flex-wrap items-center gap-3 border-b px-4 py-3 md:px-6">
          <SidebarTrigger />
          <div className="flex min-w-0 flex-1 flex-col gap-0.5">
            <h1 className="text-lg font-semibold tracking-tight">{current.label}</h1>
            {!current.dated && <p className="text-xs text-muted-foreground">This section has its own dates.</p>}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {period && <Button variant="ghost" size="sm" disabled={!current.dated} onClick={() => setPeriod(null)}>Back to today</Button>}
            <DateRange label="Period" disabled={!current.dated} max={today} value={shown} onChange={setPeriod} />
            <Pick label="Compare with" disabled={!current.dated} value={cmpMode} onChange={setCmpMode}
                  options={[["prev", "vs previous"], ["week", "vs week earlier"], ["custom", "vs custom"], ["none", "No comparison"]]} />
            {cmpMode === "custom" && <DateRange label="Comparison dates" disabled={!current.dated} max={today} value={cmpRange} onChange={setCmpRange} />}
            <Button variant="outline" size="sm" onClick={refresh}><RefreshCwIcon aria-hidden="true" />Refresh</Button>
          </div>
        </header>
        <main className="flex min-w-0 flex-col gap-6 p-4 md:p-6">
          {current.render(win, (to, first, last) => { setPeriod({ start: first, end: last }); setTab(to); }, refresh)}
        </main>
      </SidebarInset>
    </SidebarProvider>
  );
}
