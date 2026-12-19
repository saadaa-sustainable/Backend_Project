"use client";

import { useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  RiAlertLine, RiBarChartBoxLine, RiBookOpenLine, RiDatabase2Line, RiFunctionLine, RiHammerLine, RiHome5Line, RiRefreshLine,
  RiRobot2Line, RiSettings3Line, RiSideBarFill, RiSideBarLine, RiTableLine, RiTimeLine, type RemixiconComponentType,
} from "@remixicon/react";

import { Chip } from "@/components/base/badges/chip";
import { cx } from "@/utils/cx";

type Item = { href: string; label: string; icon: RemixiconComponentType };
// The same destinations as the current dashboard's two sidebars, in one rail.
// Analytics stays ONE entry: its sections keep their own group strip and tabs.
const NAV: { group: string; items: Item[] }[] = [
  { group: "Overview", items: [
    { href: "/user", label: "Home", icon: RiHome5Line },
    { href: "/user/analytics", label: "Analytics", icon: RiBarChartBoxLine },
  ] },
  { group: "Data", items: [
    { href: "/user/fetch", label: "Fetch Status", icon: RiRefreshLine },
    { href: "/user/schema", label: "Schema Browser", icon: RiTableLine },
    { href: "/user/computational", label: "Computational Layer", icon: RiFunctionLine },
  ] },
  { group: "Tools", items: [
    { href: "/user/assistant", label: "AI Assistant", icon: RiRobot2Line },
    { href: "/user/docs", label: "Docs", icon: RiBookOpenLine },
  ] },
  { group: "Admin", items: [
    { href: "/schema", label: "Schema Browser", icon: RiDatabase2Line },
    { href: "/build", label: "Build Table", icon: RiHammerLine },
    { href: "/customize", label: "Customise Columns", icon: RiSettings3Line },
    { href: "/assistant", label: "AI Assistant", icon: RiRobot2Line },
    { href: "/fetch", label: "Fetch Trigger", icon: RiRefreshLine },
    { href: "/errors", label: "Error Logs", icon: RiAlertLine },
    { href: "/cron", label: "Cron / Sync Status", icon: RiTimeLine },
  ] },
];
const HREFS = NAV.flatMap((g) => g.items.map((i) => i.href));

export function Shell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname() ?? "/";
  const [slim, setSlim] = useState(false); // the sidebar, collapsed to icons
  // The longest match wins, so /user/schema lights its own row and not /user.
  const active = HREFS.filter((h) => pathname === h || pathname.startsWith(h + "/")).sort((a, b) => b.length - a.length)[0];

  return (
    <div className="flex h-full flex-col md:flex-row">
      <nav aria-label="Sections"
           className={cx("flex shrink-0 gap-1 overflow-x-auto bg-neutral-950 p-3 transition-[width] duration-200 md:h-full md:flex-col md:gap-4 md:overflow-x-hidden md:overflow-y-auto",
                         slim ? "md:w-14" : "md:w-60")}>
        <div className={cx("hidden items-center gap-2 md:flex", slim ? "justify-center" : "justify-between ps-2")}>
          {!slim && (
            <Link href="/" className="flex min-w-0 flex-col outline-none focus-visible:ring-2 focus-visible:ring-white">
              <span className="text-body-medium whitespace-nowrap text-white">Internal Database</span>
              <span className="flex items-center gap-2 text-caption-1-medium text-neutral-400">Analytical Tool <Chip variant="subtle" color="blue">Draft</Chip></span>
            </Link>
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
              const on = s.href === active;
              return (
                <Link key={s.href} href={s.href} aria-current={on ? "page" : undefined} aria-label={`${g.group}: ${s.label}`} title={slim ? s.label : undefined}
                      className={cx(
                        "flex h-8 shrink-0 items-center gap-2 rounded-lg px-2 text-body-2-medium whitespace-nowrap outline-none focus-visible:ring-2 focus-visible:ring-white",
                        slim && "md:justify-center",
                        on ? "bg-neutral-800 text-white" : "text-neutral-400 hover:bg-neutral-900 hover:text-white",
                      )}>
                  <s.icon className={cx("size-4 shrink-0", on ? "text-white" : "text-neutral-500")} aria-hidden />
                  <span className={cx(slim && "md:hidden")}>{s.label}</span>
                </Link>
              );
            })}
          </div>
        ))}
      </nav>
      <main className="min-w-0 flex-1 overflow-y-auto bg-bg-base">{children}</main>
    </div>
  );
}
