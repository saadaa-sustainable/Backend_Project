import Link from "next/link";
import { ActivityIcon, ArrowRightIcon, BoxesIcon, CalculatorIcon, FileSearchIcon, FlagIcon, GaugeIcon, ListChecksIcon, type LucideIcon } from "lucide-react";

import { SourceLogo } from "@/components/tracker/source-logo";
import { LivePreview } from "@/components/tracker/live-preview";
import { Badge } from "@/components/reui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";

/** The three jobs the app is opened for most, each linked to the screen that does it. */
const HEROES: [icon: LucideIcon, title: string, text: string, points: string[], to: string, cta: string][] = [
  [GaugeIcon, "Real-time spend tracking", "See Meta, Google and WhatsApp spend against sales for every hour of the day, next to the same hours yesterday or last week.",
    ["Spend, sessions, orders and sales by the hour", "ROAS, CAC and cost per session as they move", "Each figure coloured by the source it came from"], "tracker", "Open Hourly Tracker"],
  [CalculatorIcon, "Live P&L calculator", "Walk from total sales to contribution margin with your own costs, and see the break-even ROAS the day has to clear.",
    ["COGS, logistics, payment fees, GST and returns as editable assumptions", "Break-even and target-margin ROAS, recalculated as you type", "Contribution margin hour by hour"], "pnl", "Open Live P&L"],
  [FileSearchIcon, "Landing pages by UTM source", "Find which pages turn paid traffic into orders, and which ads are sending visitors to each one.",
    ["Sessions, conversion rate and sales for every landing page", "The ads behind each page, matched by landing URL and UTM tags", "A page check that flags broken or redirected destinations"], "pages", "Open landing pages"],
];
const MORE: [icon: LucideIcon, title: string, text: string, to: string][] = [
  [ListChecksIcon, "Decision checks", "Five rules that say what needs attention today, with the evidence and the screen to act in.", "overview"],
  [FlagIcon, "Campaign and sale-period reports", "Look up one Meta campaign by name, or total the whole store across a sale.", "campaigns"],
  [BoxesIcon, "Inventory and operations", "Stock by product, colour and size, and the dispatch desk for coin orders.", "inventory"],
];
/** What each connected source supplies. Only sources the app reads today are listed. */
const CONNECTORS: [name: string, kind: string, feeds: string, cadence: string][] = [
  ["Shopify", "Store", "Orders, sales, discounts, sessions, stock", "Every hour"],
  ["Meta Ads", "Advertising", "Spend, impressions, campaigns, audiences, budgets", "Every hour"],
  ["Google Ads", "Advertising", "Spend and campaign budgets", "Every hour"],
  ["Google Analytics 4", "Analytics", "First-click attribution and revenue per user", "Every hour, a few hours late"],
  ["Kwikchat", "WhatsApp", "WhatsApp campaign spend", "File upload"],
  ["Google Sheets", "Files", "The production sheet and the virtual stock file", "When loaded"],
];

/** From nothing connected to a decision, in the order a new user meets it. */
const STEPS: [title: string, text: string, to: string, cta: string][] = [
  ["Connect your sources", "Link the store, the ad accounts and analytics once. Files such as WhatsApp spend are uploaded.", "sources", "See the sources"],
  ["Let it sync every hour", "Each source is pulled on the hour. The sidebar shows when it last synced and which source is behind.", "sources", "Check sync status"],
  ["Start at the Overview", "Sales, orders, spend, ROAS and margin for today, each against yesterday, on one screen.", "overview", "Open Overview"],
  ["Read what needs a decision", "Five checks are marked Act, Watch or On track, with the numbers behind each.", "overview", "See the checks"],
  ["Drill into the cause", "Follow a check into spend by the hour, the live P&L or the landing pages behind the traffic.", "tracker", "Open Hourly Tracker"],
  ["Act, then watch it move", "Change the budget, fix the page or restock, and see the next hour's figures respond.", "budget", "Open Budget Board"],
];

const go = (to: string) => <Link href={`/app#${to}`} />;

export default function Landing() {
  return (
    <div className="flex min-h-svh flex-col">
      <header className="flex items-center justify-between gap-4 border-b px-4 py-3 md:px-8">
        <span className="flex items-center gap-2">
          <span className="flex size-8 items-center justify-center rounded-md bg-primary text-primary-foreground"><ActivityIcon className="size-4" aria-hidden="true" /></span>
          <span className="text-sm font-semibold tracking-tight">SAADAA Command</span>
        </span>
        <nav className="flex items-center gap-2" aria-label="Page">
          <Button variant="ghost" size="sm" className="max-sm:hidden" nativeButton={false} render={<a href="#how-it-works" />}>How it works</Button>
          <Button variant="ghost" size="sm" className="max-sm:hidden" nativeButton={false} render={<a href="#use-cases" />}>Use cases</Button>
          <Button variant="ghost" size="sm" className="max-sm:hidden" nativeButton={false} render={<a href="#connectors" />}>Connectors</Button>
          <Button size="sm" nativeButton={false} render={go("overview")}>Open the app</Button>
        </nav>
      </header>

      <main className="mx-auto flex w-full max-w-6xl flex-col gap-16 px-4 py-12 md:px-8 md:py-16">
        <section className="grid items-center gap-8 lg:grid-cols-[1.2fr_1fr]">
          <div className="flex flex-col gap-4">
            <Badge variant="info-light" className="self-start">Commerce intelligence</Badge>
            <h1 className="text-4xl font-semibold tracking-tight text-balance md:text-5xl">Every source in one place, so today&rsquo;s decision is made on today&rsquo;s numbers.</h1>
            <p className="max-w-xl text-base text-muted-foreground">Connect the store, the ad accounts and analytics, then track spend by the hour, model profit live and see which landing pages convert.</p>
            <div className="flex flex-wrap items-center gap-2">
              <Button nativeButton={false} render={go("overview")}>Open the app<ArrowRightIcon aria-hidden="true" /></Button>
              <Button variant="outline" nativeButton={false} render={<a href="#how-it-works" />}>See how it works</Button>
            </div>
            <p className="flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
              {CONNECTORS.map(([name]) => <span key={name} title={name}><SourceLogo name={name} className="size-4" /></span>)}
              <span>{CONNECTORS.length} sources connected · refreshed every hour</span>
            </p>
          </div>
          <LivePreview />
        </section>

        <section id="how-it-works" className="flex scroll-mt-8 flex-col gap-6">
          <div className="flex flex-col gap-0.5">
            <h2 className="text-2xl font-semibold tracking-tight">Your organisation&rsquo;s numbers in six steps</h2>
            <p className="text-sm text-muted-foreground">From connecting a source to acting on what it shows, all in one app.</p>
          </div>
          <ol className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {STEPS.map(([title, text, to, cta], i) => (
              <li key={title} className="flex">
                <Card size="sm" className="w-full">
                  <CardHeader>
                    <span className="flex items-center gap-2 text-xs font-medium text-muted-foreground">
                      <span className="flex size-6 items-center justify-center rounded-full bg-primary text-primary-foreground tabular-nums" aria-hidden="true">{i + 1}</span>
                      Step {i + 1} of {STEPS.length}
                    </span>
                    <CardTitle>{title}</CardTitle>
                    <CardDescription>{text}</CardDescription>
                  </CardHeader>
                  <CardContent className="flex flex-1 flex-col justify-end gap-3">
                    {i === 0 && (
                      <span className="flex flex-wrap items-center gap-3" aria-label={CONNECTORS.map((c) => c[0]).join(", ")}>
                        {CONNECTORS.map(([name]) => <span key={name} title={name}><SourceLogo name={name} /></span>)}
                      </span>
                    )}
                    <Link href={`/app#${to}`} className="flex items-center gap-1 self-start text-sm font-medium underline-offset-4 outline-none hover:underline focus-visible:underline">
                      {cta}<ArrowRightIcon className="size-4" aria-hidden="true" />
                    </Link>
                  </CardContent>
                </Card>
              </li>
            ))}
          </ol>
        </section>

        <section id="use-cases" className="flex scroll-mt-8 flex-col gap-6">
          <div className="flex flex-col gap-0.5">
            <h2 className="text-2xl font-semibold tracking-tight">What you can do with it</h2>
            <p className="text-sm text-muted-foreground">The three jobs it is opened for most.</p>
          </div>
          <div className="grid gap-4 lg:grid-cols-3">
            {HEROES.map(([Icon, title, text, points, to, cta]) => (
              <Card key={title}>
                <CardHeader>
                  <Icon className="size-5 text-muted-foreground" aria-hidden="true" />
                  <CardTitle>{title}</CardTitle>
                  <CardDescription>{text}</CardDescription>
                </CardHeader>
                <CardContent className="flex-1">
                  <ul className="flex list-disc flex-col gap-2 ps-4 text-sm text-muted-foreground">
                    {points.map((p) => <li key={p}>{p}</li>)}
                  </ul>
                </CardContent>
                <CardFooter>
                  <Button variant="outline" size="sm" nativeButton={false} render={go(to)}>{cta}<ArrowRightIcon aria-hidden="true" /></Button>
                </CardFooter>
              </Card>
            ))}
          </div>
          <div className="grid gap-4 md:grid-cols-3">
            {MORE.map(([Icon, title, text, to]) => (
              <Card key={title} size="sm">
                <CardHeader>
                  <Icon className="size-4 text-muted-foreground" aria-hidden="true" />
                  <CardTitle><Link href={`/app#${to}`} className="underline-offset-4 outline-none hover:underline focus-visible:underline">{title}</Link></CardTitle>
                  <CardDescription>{text}</CardDescription>
                </CardHeader>
              </Card>
            ))}
          </div>
        </section>

        <section id="connectors" className="flex scroll-mt-8 flex-col gap-6">
          <div className="flex flex-col gap-0.5">
            <h2 className="text-2xl font-semibold tracking-tight">Connectors</h2>
            <p className="text-sm text-muted-foreground">The sources the app reads today, what each one supplies and how often it refreshes.</p>
          </div>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {CONNECTORS.map(([name, kind, feeds, cadence]) => (
              <Card key={name} size="sm">
                <CardHeader>
                  <SourceLogo name={name} className="size-6" />
                  <CardTitle>{name}</CardTitle>
                  <CardDescription>{kind}</CardDescription>
                </CardHeader>
                <CardContent className="flex flex-col gap-2 text-sm text-muted-foreground">
                  <span>{feeds}</span>
                  <Badge size="sm" variant="secondary" className="self-start">{cadence}</Badge>
                </CardContent>
              </Card>
            ))}
          </div>
          <p className="text-sm text-muted-foreground">Live status for each source is on the <Link href="/app#sources" className="text-foreground underline underline-offset-4">Sources</Link> screen.</p>
        </section>
      </main>
    </div>
  );
}
