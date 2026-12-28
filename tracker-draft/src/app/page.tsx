"use client";

import { useState } from "react";
import { parseDate } from "@internationalized/date";
import {
  RiArchiveLine, RiBookOpenLine, RiCoinLine, RiShoppingBag3Line, RiFileLine, RiFlagLine, RiGroupLine, RiLineChartLine, RiLinksLine, RiMegaphoneLine,
  RiLogoutBoxRLine, RiPriceTag3Line, RiRefreshLine, RiShieldUserLine, RiSideBarFill, RiSideBarLine, RiStackLine, RiTimeLine, RiWalletLine, type RemixiconComponentType,
} from "@remixicon/react";

import { Chip } from "@/components/base/badges/chip";
import { Button } from "@/components/base/buttons/button";
import { DateRangePicker } from "@/components/base/date-picker/date-range-picker";
// shortcut: BoardUI's Select swallows the first click after a choice, so the comparison is a segmented control; switch back when that is fixed.
import { SegmentedControl, SegmentedControlItem } from "@/components/base/segmented-control/segmented-control";
import { HourlySection } from "@/components/tracker/hourly";
import {
  AudienceSection, BudgetSection, CoinsSection, SaleOrdersSection, InventorySection, LandingAdsSection,
  LandingPagesSection, OffersSection, QuantitySection, SourcesSection,
} from "@/components/tracker/sections";
import { PnlSection } from "@/components/tracker/pnl";
import { CampaignsSection } from "@/components/tracker/campaigns";
import { UtmSection } from "@/components/tracker/utm";
import { AccessGate, AccessSection, signOut } from "@/components/tracker/access";
import { useAccess, type Me } from "@/lib/auth";
import { useApi, type Win } from "@/lib/tracker";
import { cx } from "@/utils/cx";

type Open = (tab: "tracker" | "pnl", first: string, last: string) => void;
type Section = (p: Win, open: Open) => React.ReactNode;
type Range = { start: string; end: string };
const shift = (iso: string, days: number) => parseDate(iso).add({ days }).toString();
const asValue = (r: Range) => ({ start: parseDate(r.start), end: parseDate(r.end) });
type Item = { id: string; label: string; icon: RemixiconComponentType; dated: boolean; render: Section };
// The live tracker's sections, grouped for the side navigation. `dated` = the day picker applies.
const NAV: { group: string; items: Item[] }[] = [
  { group: "Sales", items: [
    { id: "tracker", label: "Hourly Tracker", icon: RiTimeLine, dated: true, render: (p) => <HourlySection {...p} /> },
    { id: "pnl", label: "Live P&L", icon: RiLineChartLine, dated: true, render: (p) => <PnlSection {...p} /> },
    { id: "quantity", label: "Quantity", icon: RiStackLine, dated: true, render: (p) => <QuantitySection {...p} /> },
    { id: "campaigns", label: "Campaigns", icon: RiFlagLine, dated: false, render: (p, open) => <CampaignsSection {...p} open={open} /> },
  ] },
  { group: "Marketing", items: [
    { id: "offers", label: "Offers", icon: RiPriceTag3Line, dated: true, render: (p) => <OffersSection {...p} /> },
    { id: "audience", label: "Audience", icon: RiGroupLine, dated: true, render: (p) => <AudienceSection {...p} /> },
    { id: "budget", label: "Budget Board", icon: RiWalletLine, dated: true, render: (p) => <BudgetSection {...p} /> },
    { id: "utm", label: "Last Click UTM", icon: RiLinksLine, dated: true, render: (p) => <UtmSection {...p} /> },
  ] },
  { group: "Landing pages", items: [
    { id: "pages", label: "By page", icon: RiFileLine, dated: true, render: (p) => <LandingPagesSection {...p} /> },
    { id: "ads", label: "By ad", icon: RiMegaphoneLine, dated: true, render: (p) => <LandingAdsSection {...p} /> },
  ] },
  { group: "Operations", items: [
    { id: "inventory", label: "Inventory", icon: RiArchiveLine, dated: false, render: (p) => <InventorySection {...p} /> },
    { id: "coins", label: "Coin Orders", icon: RiCoinLine, dated: false, render: (p) => <CoinsSection {...p} /> },
    { id: "b2g1", label: "B2G1 Orders", icon: RiShoppingBag3Line, dated: false, render: (p) => <SaleOrdersSection {...p} /> },
  ] },
  { group: "Reference", items: [
    { id: "sources", label: "Sources", icon: RiBookOpenLine, dated: false, render: (p) => <SourcesSection {...p} /> },
  ] },
];
const ITEMS = NAV.flatMap((g) => g.items);

/** Sign-in first: nothing of the tracker is drawn until the API says who this is. */
export default function TrackerPage() {
  const [access, recheck] = useAccess();
  if (access.state !== "ok") return <AccessGate access={access} recheck={recheck} />;
  return <TrackerDraft me={access.me} onSignOut={() => signOut(recheck)} />;
}

function TrackerDraft({ me, onSignOut }: { me: Me; onSignOut: () => void }) {
  // What this person may open. With sign-in off (`!me.enabled`) that is everything.
  const allowed = new Set(me.sections);
  const nav = NAV.map((g) => ({ ...g, items: g.items.filter((s) => allowed.has(s.id)) })).filter((g) => g.items.length);
  if (me.role === "admin") {
    nav.push({ group: "Admin", items: [{ id: "access", label: "Access", icon: RiShieldUserLine, dated: false,
      render: () => <AccessSection sections={ITEMS.map((s) => ({ id: s.id, label: s.label }))} /> }] });
  }
  const items = nav.flatMap((g) => g.items);
  const [period, setPeriod] = useState<Range | null>(null); // null = today, as the API decides, and it rolls over at midnight
  const [cmpMode, setCmpMode] = useState<"prev" | "week" | "custom" | "none">("prev");
  const [cmpRange, setCmpRange] = useState<Range | null>(null);
  const [tick, setTick] = useState(0);
  const [tab, setTab] = useState("tracker");
  const [slim, setSlim] = useState(false); // the sidebar, collapsed to icons
  // Only for the calendar's limits and the day "today" resolves to.
  const meta = useApi("hourly-tracker?compare=false", 0).data;
  const current = items.find((s) => s.id === tab) ?? items[0];

  const today = (meta?.today?.day as string | undefined) ?? new Date().toISOString().slice(0, 10);
  const shown: Range = period ?? { start: today, end: today };
  const wide = shown.start !== shown.end;
  // "Previous" is the API's own default, so nothing is sent for it.
  const cmp = cmpMode === "none" ? "&compare=false"
    : cmpMode === "week" ? `&compare_to=${shift(shown.end, -7)}${wide ? `&compare_from=${shift(shown.start, -7)}` : ""}`
    : cmpMode === "custom" && cmpRange ? `&compare_to=${cmpRange.end}${cmpRange.start !== cmpRange.end ? `&compare_from=${cmpRange.start}` : ""}`
    : "";
  const win: Win = { day: period ? period.end : null, from: period && wide ? period.start : null, cmp, cmpMode, cmpRange, tick };

  return (
    <div className="flex min-h-screen flex-col md:flex-row">
      {/* A black rail of grouped links; the open page is the lit row. Collapses to icons. */}
      <nav aria-label="Tracker sections"
           className={cx("flex shrink-0 gap-1 overflow-x-auto bg-neutral-950 p-3 transition-[width] duration-200 md:sticky md:top-0 md:h-screen md:flex-col md:gap-4 md:overflow-x-hidden md:overflow-y-auto",
                         slim ? "md:w-14" : "md:w-60")}>
        <div className={cx("hidden items-center gap-2 md:flex", slim ? "justify-center" : "justify-between ps-2")}>
          {!slim && (
            <span className="flex items-center gap-2">
              <span className="text-body-medium text-white">Live Tracker</span>
              <Chip variant="subtle" color="lime">Live</Chip>
            </span>
          )}
          <button type="button" aria-expanded={!slim} aria-label={slim ? "Expand the sidebar" : "Collapse the sidebar"} title={slim ? "Expand" : "Collapse"}
                  onClick={() => setSlim((v) => !v)}
                  className="flex size-8 shrink-0 cursor-pointer items-center justify-center rounded-lg text-neutral-400 outline-none hover:bg-neutral-800 hover:text-white focus-visible:ring-2 focus-visible:ring-white">
            {slim ? <RiSideBarLine className="size-4" aria-hidden /> : <RiSideBarFill className="size-4" aria-hidden />}
          </button>
        </div>
        {nav.map((g, gi) => (
          <div key={g.group} className={cx("flex gap-1 md:flex-col md:gap-0.5", slim && gi > 0 && "md:border-t md:border-neutral-800 md:pt-3")}>
            {!slim && <p className="hidden px-2 pb-1 text-caption-1-medium text-neutral-500 md:block">{g.group}</p>}
            {g.items.map((s) => {
              const on = s.id === tab;
              return (
                <button key={s.id} type="button" aria-current={on ? "page" : undefined} onClick={() => setTab(s.id)}
                        aria-label={s.label} title={slim ? s.label : undefined}
                        className={cx(
                          "flex h-8 shrink-0 cursor-pointer items-center gap-2 rounded-lg px-2 text-start text-body-2-medium whitespace-nowrap outline-none focus-visible:ring-2 focus-visible:ring-white",
                          slim && "md:justify-center",
                          on ? "bg-neutral-800 text-white" : "text-neutral-400 hover:bg-neutral-900 hover:text-white",
                        )}>
                  <s.icon className={cx("size-4 shrink-0", on ? "text-white" : "text-neutral-500")} aria-hidden />
                  <span className={cx(slim && "md:hidden")}>{s.label}</span>
                </button>
              );
            })}
          </div>
        ))}
        {me.enabled && (
          <div className={cx("hidden items-center gap-2 border-t border-neutral-800 pt-3 md:mt-auto md:flex", slim ? "justify-center" : "justify-between ps-2")}>
            {!slim && <span className="min-w-0 truncate text-caption-1-medium text-neutral-400" title={me.email}>{me.email}</span>}
            <button type="button" aria-label="Sign out" title="Sign out" onClick={onSignOut}
                    className="flex size-8 shrink-0 cursor-pointer items-center justify-center rounded-lg text-neutral-400 outline-none hover:bg-neutral-800 hover:text-white focus-visible:ring-2 focus-visible:ring-white">
              <RiLogoutBoxRLine className="size-4" aria-hidden />
            </button>
          </div>
        )}
      </nav>

      <main className="flex min-w-0 flex-1 flex-col gap-6 p-6">
        <header className="flex flex-wrap items-center justify-between gap-4">
          <h1 className="text-title-2-medium text-text-primary">{current?.label ?? "Live Tracker"}</h1>
          <div className="flex flex-wrap items-center gap-2">
            {current && !current.dated && <p className="text-body-2-medium text-text-tertiary">This section has its own dates</p>}
            {period && <Button variant="ghost" size="small" disabled={!current?.dated} onClick={() => setPeriod(null)}>Back to today</Button>}
            <DateRangePicker aria-label="Period" isDisabled={!current?.dated} value={asValue(shown)}
                             onChange={(v) => v && setPeriod({ start: v.start.toString(), end: v.end.toString() })} />
            <SegmentedControl aria-label="Compare with" isDisabled={!current?.dated} selectedKeys={new Set([cmpMode])}
                              onSelectionChange={(keys) => { const k = [...keys][0]; if (k) setCmpMode(k as typeof cmpMode); }}>
              <SegmentedControlItem id="prev">vs previous</SegmentedControlItem>
              <SegmentedControlItem id="week">vs week earlier</SegmentedControlItem>
              <SegmentedControlItem id="custom">vs custom</SegmentedControlItem>
              <SegmentedControlItem id="none">No comparison</SegmentedControlItem>
            </SegmentedControl>
            {cmpMode === "custom" && (
              <DateRangePicker aria-label="Comparison dates" placeholder="Comparison dates" isDisabled={!current?.dated}
                               value={cmpRange ? asValue(cmpRange) : null}
                               onChange={(v) => v && setCmpRange({ start: v.start.toString(), end: v.end.toString() })} />
            )}
            <Button variant="secondary" size="small" leadingIcon={RiRefreshLine} onClick={() => setTick((n) => n + 1)}>Refresh</Button>
          </div>
        </header>
        {current
          ? current.render(win, (to, first, last) => { setPeriod({ start: first, end: last }); setTab(to); })
          : <p className="text-body-regular text-text-secondary">No section has been switched on for {me.email} yet. Ask an admin.</p>}
      </main>
    </div>
  );
}
