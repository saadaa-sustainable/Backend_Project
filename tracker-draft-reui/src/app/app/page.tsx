"use client";

import { useEffect, useState, type ReactNode } from "react";
import Link from "next/link";
import { ActivityIcon, BookOpenIcon, LayoutDashboardIcon, BoxesIcon, ClockIcon, CoinsIcon, FileTextIcon, FlagIcon, LineChartIcon, MegaphoneIcon, PackageIcon, RefreshCwIcon, TagIcon, UsersIcon, WalletIcon, type LucideIcon } from "lucide-react";

import { CampaignsSection } from "@/components/tracker/campaigns";
import { HourlySection } from "@/components/tracker/hourly";
import { DateRange, Pick, type Range } from "@/components/tracker/kit";
import { OverviewSection, sourceHealth } from "@/components/tracker/overview";
import { PnlSection } from "@/components/tracker/pnl";
import { AudienceSection, BudgetSection, CoinsSection, InventorySection, LandingAdsSection, LandingPagesSection, OffersSection, QuantitySection, SourcesSection } from "@/components/tracker/sections";
import { Button } from "@/components/ui/button";
import { Sidebar, SidebarContent, SidebarFooter, SidebarGroup, SidebarGroupContent, SidebarGroupLabel, SidebarHeader, SidebarInset, SidebarMenu, SidebarMenuButton, SidebarMenuItem, SidebarProvider, SidebarRail, SidebarTrigger } from "@/components/ui/sidebar";
import { useApi, type Rec, type Win } from "@/lib/tracker";

type Open = (tab: "tracker" | "pnl", first: string, last: string) => void;
/** `dated` sections follow the header's period and comparison; the rest keep their own dates. */
type Item = { id: string; label: string; about: string; icon: LucideIcon; dated: boolean; render: (w: Win, open: Open, refresh: () => void, go: (tab: string) => void) => ReactNode };
const NAV: { group: string; items: Item[] }[] = [
  { group: "Decide", items: [
    { id: "overview", label: "Overview", about: "Where the business stands, what needs a decision, and whether the data is current.", icon: LayoutDashboardIcon, dated: true, render: (w, _o, _r, go) => <OverviewSection win={w} go={go} /> },
  ] },
  { group: "Sales", items: [
    { id: "tracker", label: "Hourly Tracker", about: "Sales, traffic and spend for the day, hour by hour.", icon: ClockIcon, dated: true, render: (w, _, refresh) => <HourlySection win={w} onRefresh={refresh} /> },
    { id: "pnl", label: "Live P&L", about: "From total sales to contribution margin, with your own cost assumptions.", icon: LineChartIcon, dated: true, render: (w) => <PnlSection {...w} /> },
    { id: "quantity", label: "Quantity", about: "Units, basket size and what customers are buying.", icon: BoxesIcon, dated: true, render: (w) => <QuantitySection {...w} /> },
    { id: "campaigns", label: "Campaigns", about: "A Meta campaign or a sale period, across its dates.", icon: FlagIcon, dated: false, render: (w, open) => <CampaignsSection {...w} open={open} /> },
  ] },
  { group: "Marketing", items: [
    { id: "offers", label: "Offers", about: "Which discount codes and offers are earning their cost.", icon: TagIcon, dated: false, render: (w) => <OffersSection {...w} /> },
    { id: "audience", label: "Audience", about: "Meta spend and return by audience type.", icon: UsersIcon, dated: true, render: (w) => <AudienceSection {...w} /> },
    { id: "budget", label: "Budget Board", about: "Where the budget sits and how it is pacing.", icon: WalletIcon, dated: true, render: (w) => <BudgetSection {...w} /> },
  ] },
  { group: "Landing pages", items: [
    { id: "pages", label: "By page", about: "Traffic and conversion for each landing page.", icon: FileTextIcon, dated: true, render: (w) => <LandingPagesSection {...w} /> },
    { id: "ads", label: "By ad", about: "The ads sending traffic to each landing page.", icon: MegaphoneIcon, dated: true, render: (w) => <LandingAdsSection {...w} /> },
  ] },
  { group: "Operations", items: [
    { id: "inventory", label: "Inventory", about: "Stock on hand by product, colour and size.", icon: PackageIcon, dated: false, render: (w) => <InventorySection {...w} /> },
    { id: "coins", label: "Coin Orders", about: "Silver-coin orders and their dispatch.", icon: CoinsIcon, dated: false, render: (w) => <CoinsSection {...w} /> },
  ] },
  { group: "Reference", items: [
    { id: "sources", label: "Sources", about: "Where each figure comes from and when it refreshes.", icon: BookOpenIcon, dated: false, render: (w) => <SourcesSection {...w} /> },
  ] },
];
const ITEMS = NAV.flatMap((g) => g.items);
const istToday = () => new Date(Date.now() + 5.5 * 3600_000).toISOString().slice(0, 10);
const shift = (iso: string, days: number) => new Date(Date.parse(iso) + days * 86_400_000).toISOString().slice(0, 10);

export default function Page() {
  const [tab, setTab] = useState("overview");
  // The landing page links straight to a section: /app#pnl.
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { const id = location.hash.slice(1); if (ITEMS.some((s) => s.id === id)) setTab(id); }, []);
  const [period, setPeriod] = useState<Range | null>(null); // null = today, as the API decides
  const [cmpMode, setCmpMode] = useState<"prev" | "week" | "custom" | "none">("prev");
  const [cmpRange, setCmpRange] = useState<Range | null>(null);
  const [tick, setTick] = useState(0);
  const current = ITEMS.find((s) => s.id === tab) ?? ITEMS[0];
  const refresh = () => setTick((n) => n + 1);

  // Today's feed, for the sync line in the sidebar; sections fetch their own windows.
  const live = useApi<Rec>("hourly-tracker?compare=false", tick).data;
  const health = sourceHealth(live, useApi<Rec>("kwikchat/status", tick).data);
  const behind = health.filter((x) => x.behind);
  const synced = live?.fetched_at ? new Date(live.fetched_at).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", timeZone: "Asia/Kolkata" }) : "";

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
          <Link href="/" title="About this app" className="flex items-center gap-2 rounded-md px-1 py-1 outline-none focus-visible:ring-2 focus-visible:ring-sidebar-ring">
            <span className="flex size-8 shrink-0 items-center justify-center rounded-md bg-sidebar-primary text-sidebar-primary-foreground"><ActivityIcon className="size-4" aria-hidden="true" /></span>
            <span className="flex min-w-0 flex-col group-data-[collapsible=icon]:hidden">
              <span className="truncate text-sm font-semibold tracking-tight text-sidebar-accent-foreground">SAADAA Command</span>
              <span className="truncate text-xs text-sidebar-foreground/70">Commerce intelligence</span>
            </span>
          </Link>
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
        <SidebarFooter>
          <button type="button" onClick={() => setTab("sources")} title="Open Sources"
                  className="flex items-center gap-2 rounded-md px-2 py-1.5 text-start text-xs text-sidebar-foreground/80 outline-none transition-colors hover:bg-sidebar-accent hover:text-sidebar-accent-foreground focus-visible:ring-2 focus-visible:ring-sidebar-ring">
            <span className={`size-2 shrink-0 rounded-full ${behind.length ? "bg-amber-400" : "bg-emerald-400"}`} aria-hidden="true" />
            <span className="min-w-0 truncate group-data-[collapsible=icon]:hidden">
              {health.length ? (behind.length ? `${behind.length} of ${health.length} sources behind` : `${health.length} sources live`) : "Checking sources…"}
              {synced && ` · synced ${synced}`}
            </span>
          </button>
        </SidebarFooter>
        <SidebarRail />
      </Sidebar>
      <SidebarInset className="min-w-0">
        <header className="flex flex-wrap items-center gap-3 border-b px-4 py-3 md:px-6">
          <SidebarTrigger />
          <div className="flex min-w-0 flex-1 flex-col gap-0.5">
            <h1 className="text-lg font-semibold tracking-tight">{current.label}</h1>
            <p className="text-xs text-muted-foreground">{current.about}{!current.dated && " This section has its own dates."}</p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {period && <Button variant="ghost" size="sm" disabled={!current.dated} onClick={() => setPeriod(null)}>Back to today</Button>}
            <DateRange label="Period" disabled={!current.dated} value={shown} onChange={setPeriod} />
            <Pick label="Compare with" disabled={!current.dated} value={cmpMode} onChange={setCmpMode}
                  options={[["prev", "vs previous"], ["week", "vs week earlier"], ["custom", "vs custom"], ["none", "No comparison"]]} />
            {cmpMode === "custom" && <DateRange label="Comparison dates" placeholder="Comparison dates" disabled={!current.dated} value={cmpRange} onChange={setCmpRange} />}
            <Button variant="outline" size="sm" onClick={refresh}><RefreshCwIcon aria-hidden="true" />Refresh</Button>
          </div>
        </header>
        <main className="flex min-w-0 flex-col gap-6 p-4 md:p-6">
          {current.render(win, (to, first, last) => { setPeriod({ start: first, end: last }); setTab(to); }, refresh, setTab)}
        </main>
      </SidebarInset>
    </SidebarProvider>
  );
}
