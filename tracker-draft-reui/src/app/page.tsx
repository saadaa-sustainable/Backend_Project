"use client";

import { useState } from "react";
import { BookOpenIcon, BoxesIcon, ClockIcon, CoinsIcon, FileTextIcon, FlagIcon, LineChartIcon, MegaphoneIcon, PackageIcon, RefreshCwIcon, TagIcon, UsersIcon, WalletIcon } from "lucide-react";

import { HourlySection } from "@/components/tracker/hourly";
import { Badge } from "@/components/reui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Sidebar, SidebarContent, SidebarGroup, SidebarGroupContent, SidebarGroupLabel, SidebarHeader, SidebarInset, SidebarMenu, SidebarMenuButton, SidebarMenuItem, SidebarProvider, SidebarRail, SidebarTrigger } from "@/components/ui/sidebar";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import type { Win } from "@/lib/tracker";

// The live tracker's sections. Only Hourly Tracker is drafted in ReUI so far.
const NAV = [
  ["Sales", [["Hourly Tracker", ClockIcon], ["Live P&L", LineChartIcon], ["Quantity", BoxesIcon], ["Campaigns", FlagIcon]]],
  ["Marketing", [["Offers", TagIcon], ["Audience", UsersIcon], ["Budget Board", WalletIcon]]],
  ["Landing pages", [["By page", FileTextIcon], ["By ad", MegaphoneIcon]]],
  ["Operations", [["Inventory", PackageIcon], ["Coin Orders", CoinsIcon]]],
  ["Reference", [["Sources", BookOpenIcon]]],
] as const;
const COMPARE = [["prev", "vs previous"], ["week", "vs week earlier"], ["none", "No comparison"]] as const;
const istToday = () => new Date(Date.now() + 5.5 * 3600_000).toISOString().slice(0, 10);
const back = (iso: string, days: number) => new Date(Date.parse(iso) - days * 86_400_000).toISOString().slice(0, 10);

export default function Page() {
  const [day, setDay] = useState("");
  const [compare, setCompare] = useState<(typeof COMPARE)[number][0]>("prev");
  const [tick, setTick] = useState(0);
  const cmp = compare === "none" ? "&compare=false" : compare === "week" ? `&compare_to=${back(day || istToday(), 7)}` : "";
  const win: Win = { day: day || null, from: null, cmp, tick };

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
          {NAV.map(([group, items]) => (
            <SidebarGroup key={group}>
              <SidebarGroupLabel>{group}</SidebarGroupLabel>
              <SidebarGroupContent>
                <SidebarMenu>
                  {items.map(([label, Icon]) => (
                    <SidebarMenuItem key={label}>
                      <SidebarMenuButton isActive={label === "Hourly Tracker"} disabled={label !== "Hourly Tracker"} tooltip={label === "Hourly Tracker" ? label : `${label} · not drafted yet`}>
                        <Icon aria-hidden="true" /><span>{label}</span>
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
            <h1 className="text-lg font-semibold tracking-tight">Hourly Tracker</h1>
            <p className="text-xs text-muted-foreground">Sales, traffic and spend for the day, hour by hour.</p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Input type="date" aria-label="Day" className="w-auto" value={day} max={istToday()} onChange={(e) => setDay(e.target.value)} />
            <ToggleGroup aria-label="Compare with" variant="outline" size="sm" value={[compare]} onValueChange={(v) => v[0] && setCompare(v[0] as typeof compare)}>
              {COMPARE.map(([key, label]) => <ToggleGroupItem key={key} value={key}>{label}</ToggleGroupItem>)}
            </ToggleGroup>
            <Button variant="outline" size="sm" onClick={() => setTick((n) => n + 1)}><RefreshCwIcon aria-hidden="true" />Refresh</Button>
          </div>
        </header>
        <main className="flex min-w-0 flex-col gap-6 p-4 md:p-6">
          <HourlySection win={win} onRefresh={() => setTick((n) => n + 1)} />
        </main>
      </SidebarInset>
    </SidebarProvider>
  );
}
