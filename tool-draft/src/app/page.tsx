"use client";

import { useState } from "react";
import {
  RiAlertLine, RiBarChartBoxLine, RiCompass3Line, RiDashboardLine, RiDatabase2Line, RiFileListLine, RiFlaskLine, RiHammerLine,
  RiImageLine, RiLineChartLine, RiMegaphoneLine, RiPriceTag3Line, RiRefreshLine, RiRobot2Line, RiRouteLine, RiSettings3Line,
  RiSideBarFill, RiSideBarLine, RiTableLine, RiTimeLine, type RemixiconComponentType,
} from "@remixicon/react";

import { Chip } from "@/components/base/badges/chip";
import { Button } from "@/components/base/buttons/button";
import {
  AdsScreen, CpisScreen, DashboardScreen, ErrorsScreen, FlattenScreen, LogsScreen, PlannedScreen, SchemaScreen, SyncScreen,
} from "@/components/tool/screens";
import { cx } from "@/utils/cx";

type Item = { id: string; label: string; icon: RemixiconComponentType; note: string; render?: () => React.ReactNode; pattern?: "Dashboard grid" | "Table"; holds?: string };
const todo = (id: string, label: string, icon: RemixiconComponentType, pattern: "Dashboard grid" | "Table", holds: string): Item =>
  ({ id, label, icon, note: holds, pattern, holds });

// Every section of today's dashboard, under the five questions it is already grouped by, plus Data and Admin.
const NAV: { group: string; items: Item[] }[] = [
  { group: "Overview", items: [
    { id: "dashboard", label: "Dashboard", icon: RiDashboardLine, note: "Spend, revenue and traffic at a glance", render: () => <DashboardScreen /> },
    todo("hourly-tracker", "Hourly Tracker", RiTimeLine, "Dashboard grid", "Sessions, spend and revenue for each hour of the day, against another day."),
    todo("live-pnl", "Live P&L", RiLineChartLine, "Dashboard grid", "Today's profit and loss as orders arrive."),
    todo("monthly-report", "Monthly Report", RiFileListLine, "Table", "The month's figures by channel, with last month beside them."),
    todo("blended-mer", "Blended MER", RiBarChartBoxLine, "Dashboard grid", "Revenue over all ad spend, by day and by month, with the Kwikchat spend import."),
    todo("comparative", "Comparative Analysis", RiBarChartBoxLine, "Table", "Two periods side by side for every headline figure."),
  ] },
  { group: "Creative", items: [
    todo("creative-testing", "Creative Testing", RiFlaskLine, "Table", "Recently launched creatives and how their tests are going."),
    todo("asset-analysis", "Asset Analysis", RiImageLine, "Table", "Performance of each creative asset across the ads that used it."),
    todo("untested-assets", "Untested Assets", RiImageLine, "Table", "Finished creative that has not run in an ad yet."),
    todo("campaign-tracker", "Campaign Tracker", RiMegaphoneLine, "Table", "Named sale periods and how each campaign performed in them."),
  ] },
  { group: "Attribution", items: [
    todo("last-click-utm", "Last Click UTM", RiRouteLine, "Table", "Orders credited to the last ad clicked."),
    todo("first-click", "First Click", RiRouteLine, "Table", "Orders credited to the first ad that brought the customer."),
    todo("customer-journey", "Customer Journey", RiRouteLine, "Table", "The sessions a customer had before ordering."),
    todo("landing-page", "Landing Page Analysis", RiCompass3Line, "Table", "Sessions, add-to-carts and spend by landing page."),
  ] },
  { group: "Product", items: [
    { id: "ads-analyse", label: "Ads Analyse", icon: RiMegaphoneLine, note: "Every ad, with its verdict and results", render: () => <AdsScreen /> },
    { id: "cpis", label: "CPIS", icon: RiPriceTag3Line, note: "Cost per item sold, by master SKU", render: () => <CpisScreen /> },
    todo("meta-hypothesis", "Meta Hypothesis", RiFlaskLine, "Table", "Hypotheses under test on Meta and their outcomes."),
  ] },
  { group: "Data", items: [
    { id: "schema", label: "Schema Browser", icon: RiTableLine, note: "Every table in the database", render: () => <SchemaScreen /> },
    todo("explorers", "Explorers", RiCompass3Line, "Table", "Free-form queries over the Shopify and Meta data."),
    todo("assistant", "AI Assistant", RiRobot2Line, "Dashboard grid", "Ask questions of the data in plain language."),
  ] },
  { group: "Admin", items: [
    { id: "sync", label: "Sync Status", icon: RiRefreshLine, note: "Whether the data loads are running", render: () => <SyncScreen /> },
    { id: "errors", label: "Error Logs", icon: RiAlertLine, note: "Requests that failed and are waiting for a retry", render: () => <ErrorsScreen /> },
    { id: "logs", label: "Fetch Log", icon: RiFileListLine, note: "Every fetch the backend has run", render: () => <LogsScreen /> },
    { id: "build", label: "Build Jobs", icon: RiHammerLine, note: "Jobs that rebuild the reporting tables", render: () => <FlattenScreen /> },
    todo("fetch", "Fetch Trigger", RiDatabase2Line, "Table", "Start a fetch from a source by hand."),
    todo("customize", "Customise Columns", RiSettings3Line, "Table", "Add calculated columns to a table."),
  ] },
];
const ITEMS = NAV.flatMap((g) => g.items);

export default function ToolDraft() {
  const [tab, setTab] = useState("dashboard");
  const [slim, setSlim] = useState(false); // the sidebar, collapsed to icons
  const [run, setRun] = useState(0); // bumping it remounts the open screen, which refetches it
  const current = ITEMS.find((s) => s.id === tab) ?? ITEMS[0];
  const live = ITEMS.filter((s) => s.render).length;

  return (
    <div className="flex min-h-screen flex-col md:flex-row">
      <nav aria-label="Sections"
           className={cx("flex shrink-0 gap-1 overflow-x-auto bg-neutral-950 p-3 transition-[width] duration-200 md:sticky md:top-0 md:h-screen md:flex-col md:gap-4 md:overflow-x-hidden md:overflow-y-auto",
                         slim ? "md:w-14" : "md:w-64")}>
        <div className={cx("hidden items-center gap-2 md:flex", slim ? "justify-center" : "justify-between ps-2")}>
          {!slim && (
            <span className="flex min-w-0 flex-col">
              <span className="truncate text-body-medium text-white">Internal Database</span>
              <span className="truncate text-caption-1-medium text-neutral-400">Analytical Tool</span>
            </span>
          )}
          <button type="button" aria-expanded={!slim} aria-label={slim ? "Expand the sidebar" : "Collapse the sidebar"} title={slim ? "Expand" : "Collapse"}
                  onClick={() => setSlim((v) => !v)}
                  className="flex size-8 shrink-0 cursor-pointer items-center justify-center rounded-lg text-neutral-400 outline-none hover:bg-neutral-800 hover:text-white focus-visible:ring-2 focus-visible:ring-white">
            {slim ? <RiSideBarLine className="size-4" aria-hidden /> : <RiSideBarFill className="size-4" aria-hidden />}
          </button>
        </div>
        {NAV.map((g, gi) => (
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
                  <span className={cx("flex-1", slim && "md:hidden")}>{s.label}</span>
                  {/* A dot marks the screens this draft has actually redesigned. */}
                  {s.render && !slim && <span className="size-1.5 rounded-full bg-lime-400" aria-label="Redesigned in this draft" />}
                </button>
              );
            })}
          </div>
        ))}
      </nav>

      <main className="flex min-w-0 flex-1 flex-col gap-6 p-6">
        <header className="flex flex-wrap items-center justify-between gap-4">
          <div className="flex flex-col gap-0.5">
            <div className="flex items-center gap-2">
              <h1 className="text-title-2-medium text-text-primary">{current.label}</h1>
              <Chip variant="subtle" color="blue">Draft</Chip>
            </div>
            <p className="text-body-regular text-text-secondary">{current.render ? current.note : `${live} of ${ITEMS.length} sections are redesigned so far`}</p>
          </div>
          {current.render && <Button variant="secondary" size="small" leadingIcon={RiRefreshLine} onClick={() => setRun((n) => n + 1)}>Refresh</Button>}
        </header>
        <div key={`${current.id}-${run}`} className="flex min-w-0 flex-col gap-8">
          {current.render ? current.render() : <PlannedScreen label={current.label} pattern={current.pattern!} holds={current.holds!} />}
        </div>
      </main>
    </div>
  );
}
