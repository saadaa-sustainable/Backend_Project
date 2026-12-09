"use client";

/**
 * Creative Testing — uniquely tested creative ASSETS in a window,
 * laid out to match the legacy CTD dashboard's Creative Testing page
 * (creative-testing-dashboard.onrender.com/creative-testing):
 *
 *   1. New / Iteration / All tabs          (this project's addition)
 *   2. Verdict buckets   Incremental Winner … Discarded, click-to-filter
 *   3. Overview — Performance              8-tile strip, CT ROAS highlighted
 *   4. Creative Type funnel                ctype × verdict matrix
 *   5. Product Focus + Creative Focus      pill strips
 *   6. Asset table
 *
 * The unit is the ASSET, counted once — NOT the ad. One creative
 * routinely runs in several ads, so at ad grain "how many creatives did
 * we test" was unanswerable.
 *
 * NEW vs ITERATION is decided by the asset's own creation date in its
 * register, never by an ad date:
 *
 *     created inside the window, with a non-copy ad -> New Creative
 *     created before the window                     -> Iteration
 *     only ever ran as a "copy" ad                  -> Iteration
 *     no creation date on record                    -> Iteration
 *
 * That is the whole point. Measured 2026-09-15: 1,833 of 3,911 mapped
 * ads (46%) carry "copy" in the name and 604 of 1,219 assets (50%)
 * appear in at least one. Meta's duplication flow appends "- Copy" to
 * the child ad, so dating off ads would make a creative first tested in
 * March look like a brand-new September test. Anchoring on the register
 * makes that impossible by construction. Copy ads still contribute
 * spend and conversions — the same creative really did deliver through
 * them — they just never make an asset count as new.
 *
 * The funnel and both focus strips are derived client-side from the full
 * row set (the endpoint returns every asset in the window, table
 * pagination is local), using verbatim ports of CTD's detectCtype /
 * detectProductFocus so the numbers match the legacy dashboard.
 */

import { useEffect, useMemo, useState } from "react";
import {
  ApiError,
  CreativeTestingRow,
  CreativeTestingTotals,
  fetchCreativeTesting,
} from "@/lib/api";
import { ExportButton } from "@/components/ExportButton";
import { useDebouncedValue } from "@/lib/useDebouncedValue";
import { AssetAdsModal } from "./AssetAdsModal";
import { AssetPreviewCell } from "./AssetPreview";
import { AdPreviewLinks, DestinationLink } from "./AdLinks";
import { theme } from "@/lib/theme";
import { IconGraphic, IconInfluencer, IconVideo } from "./Icons";
import { MultiFilter, MultiFilterState } from "./MultiFilter";
import { DateRangePicker, resolvePreset } from "@/components/DateRangePicker";
import {
  FieldLabel,
  FilterCell,
  FilterRule,
  SectionHeader,
  Segmented,
  filterControlClass,
} from "./SectionChrome";

/** CTD's cream/gold palette. Scoped here rather than pushed into the
 *  app's design tokens, which are blue-based for every other tab. */
/** Creative Testing's palette, retired into the surface's world
 *  (2026-09-26). It used to be its own cream-and-gold identity in
 *  hard-coded hex -- which is exactly why this section looked unlike
 *  every other one, and why it was the section people liked. The look
 *  it had is now the whole surface's look, so the section joins it
 *  rather than keeping a private copy.
 *
 *  The KEYS are unchanged so the ~100 inline styles that reference them
 *  need no edit; only what they resolve to moved. `gold` is the
 *  interactive accent, which in this world is Vienna blue, and
 *  `goldFill` is the ochre reserved for data fills. */
const CT = {
  cream: theme.bgBase,
  border: theme.borderPrimary,
  muted: theme.textTertiary,
  gold: theme.accentYellow,
  goldDeep: "#16406F",
  goldFill: "#8E6608",
  ink: theme.textPrimary,
};

/** The category matrix, exactly as `ad_lifecycle`'s CASE evaluates it
 *  (app/services/silver/ad_lifecycle.py). Rows are tried top-down and the
 *  FIRST match wins, which is why a "-" can mean "not checked" rather
 *  than "must fail": by the time P0 is reached, the Winner rows have
 *  already been ruled out.
 *
 *  Presented as 3 filters, matching the legacy dashboard, while the
 *  backend stores 4 -- the legacy F2 is the OR of the backend's F2
 *  (ROAS) and F3 (Cost/NCP), and the legacy F3 is the backend's F4
 *  (Cost/FTEWV). Same logic, different numbering.
 *
 *  One row genuinely differs from the legacy dashboard and is marked:
 *  P2 is reached on ROAS ALONE here. Cost/NCP does not qualify an asset
 *  for P2, because the backend's P2 branch tests F2 only, not (F2 OR
 *  F3). Rendering it as the full OR would describe a rule this project
 *  does not run. */
type Mark = "pass" | "either" | "unchecked";

const CAT_MATRIX: {
  cat: CategoryKey;
  f1: Mark;
  f2: Mark;
  f3: Mark;
  f2Note?: string;
  action: string;
}[] = [
  {
    cat: "Incremental Winner", f1: "pass", f2: "pass", f3: "pass",
    action: "Scale aggressively. Top-tier proven creative.",
  },
  {
    cat: "Winner", f1: "pass", f2: "pass", f3: "either",
    action: "Scale. F3 close-second; iterate on cost-per-FTEWV.",
  },
  {
    cat: "P0 analysis", f1: "pass", f2: "unchecked", f3: "pass",
    action: "Impressions met and FTEWV cheap, but neither ROAS nor cost/NCP cleared. Iteration target.",
  },
  {
    cat: "P1 analysis", f1: "pass", f2: "unchecked", f3: "unchecked",
    action: "Impressions met, nothing else cleared. The creative itself is the lever.",
  },
  {
    cat: "P2 analysis", f1: "unchecked", f2: "pass", f3: "either",
    f2Note: "ROAS only",
    action: "ROAS cleared without the impressions to prove it. Give it volume before judging.",
  },
  {
    cat: "Result Awaited", f1: "unchecked", f2: "unchecked", f3: "unchecked",
    action: "Inside the 14-day buffer and matched no filter yet. Too early to call.",
  },
  {
    cat: "Discarded", f1: "unchecked", f2: "unchecked", f3: "unchecked",
    action: "Past day 14 having lit no filter. Stop spending.",
  },
];

/** One ✓ / ~ / — cell of the matrix. */
function MarkCell({ mark, note }: { mark: Mark; note?: string }) {
  const style =
    mark === "pass"
      ? { bg: "#E7EDE2", fg: "#2F6B3A", border: "#E7EDE2", glyph: "\u2713" }
      : mark === "either"
        ? { bg: "#F4EBD8", fg: "#8E6608", border: theme.warningBg, glyph: "~" }
        : { bg: "transparent", fg: "#716D64", border: "transparent", glyph: "—" };
  return (
    <div className="flex flex-col items-center gap-0.5">
      <span
        className="inline-flex h-7 w-7 items-center justify-center rounded-md border text-sm font-semibold"
        style={{ backgroundColor: style.bg, color: style.fg, borderColor: style.border }}
      >
        {style.glyph}
      </span>
      {note && (
        <span className="text-[9px] font-medium uppercase tracking-wide" style={{ color: CT.muted }}>
          {note}
        </span>
      )}
    </div>
  );
}

/** Centred section rule, as on the legacy dashboard. */
function SectionRule({ label }: { label: string }) {
  return (
    <div className="my-4 flex items-center gap-3">
      <span className="h-px flex-1" style={{ backgroundColor: CT.border }} />
      <span className="text-[11px] font-semibold uppercase tracking-[0.12em]" style={{ color: CT.muted }}>
        {label}
      </span>
      <span className="h-px flex-1" style={{ backgroundColor: CT.border }} />
    </div>
  );
}

/** One amber call-out. */
function Callout({ icon, children }: { icon: string; children: React.ReactNode }) {
  return (
    <div
      className="mb-2 flex gap-3 rounded-lg border p-3 text-sm leading-relaxed"
      style={{ backgroundColor: "#F4EBD8", borderColor: theme.warningBg, color: CT.ink }}
    >
      <span className="shrink-0" style={{ color: CT.goldDeep }}>{icon}</span>
      <div>{children}</div>
    </div>
  );
}

const PAGE_SIZE = 50;

type KindTab = "all" | "new" | "historical_discarded" | "refresh_discarded";

/** Lifetime impressions a creative has to reach to count as genuinely
 *  tested. Mirrors _CT_IMPRESSION_FLOOR in the API -- change both. */
const IMPRESSION_FLOOR = 50_000;
type MediaKey = "video" | "graphic" | "influencer";
type CategoryKey =
  | "Incremental Winner"
  | "Winner"
  | "P0 analysis"
  | "P1 analysis"
  | "P2 analysis"
  | "Result Awaited"
  | "Discarded";

const CATEGORY_ORDER: CategoryKey[] = [
  "Incremental Winner",
  "Winner",
  "P0 analysis",
  "P1 analysis",
  "P2 analysis",
  "Result Awaited",
  "Discarded",
];

const CAT_ACCENT: Record<CategoryKey, string> = {
  "Incremental Winner": "#2F6B3A",
  Winner: "#2F6B3A",
  "P0 analysis": "#1D4E89",
  "P1 analysis": "#B45309",
  "P2 analysis": "#8E6608",
  "Result Awaited": "#8E6608",
  Discarded: "#9E0C24",
};

/** The verdict as a CHIP -- flat colour field, no border, on the
 *  surface's own tokens. The accent hexes above stay where they are:
 *  they drive the funnel bars and the matrix, which are data fills.
 *  A chip is chrome, and chrome uses the tokens. */
const CAT_CHIP: Record<CategoryKey, string> = {
  "Incremental Winner": "bg-success-bg text-success-text",
  Winner: "bg-success-bg text-success-text",
  "P0 analysis": "bg-bg-muted text-text-secondary",
  "P1 analysis": "bg-bg-muted text-text-secondary",
  "P2 analysis": "bg-bg-muted text-text-secondary",
  "Result Awaited": "bg-warning-bg text-warning-text",
  Discarded: "bg-error-bg text-error-text",
};

/** Funnel column groups, matching CTD's two-row header. */
const FUNNEL_GROUPS: { label: string; cats: CategoryKey[]; tint: string }[] = [
  { label: "Winner", cats: ["Incremental Winner", "Winner"], tint: "#E7EDE2" },
  { label: "P0 analysis", cats: ["P0 analysis"], tint: "#E4EAF2" },
  { label: "P1 / P2 analysis", cats: ["P1 analysis", "P2 analysis"], tint: "#F2F0EB" },
  { label: "Awaited", cats: ["Result Awaited"], tint: theme.accentYellowBg },
  { label: "Discarded", cats: ["Discarded"], tint: "#F6E3E4" },
];
const FUNNEL_SHORT: Record<CategoryKey, string> = {
  "Incremental Winner": "Inc. Winner",
  Winner: "Winner",
  "P0 analysis": "P0",
  "P1 analysis": "P1",
  "P2 analysis": "P2",
  "Result Awaited": "Awaited",
  Discarded: "Discarded",
};

const MEDIA_META: Record<MediaKey, { icon: React.ReactNode; label: string; cls: string }> = {
  // Tailwind's violet/sky/rose are off this surface's palette -- the
  // media chips now print on the world's own fields.
  video: { icon: <IconVideo />, label: "Video",
           cls: "bg-accent-purple-bg text-accent-purple border-transparent" },
  graphic: { icon: <IconGraphic />, label: "Graphic",
             cls: "bg-info-bg text-info-text border-transparent" },
  influencer: { icon: <IconInfluencer />, label: "Influencer",
                cls: "bg-warning-bg text-warning-text border-transparent" },
};


// ── CTD-verbatim classifiers ────────────────────────────────────────
type ProductFocusKey = "Home" | "Category" | "Collection" | "Product" | "Others";
const PRODUCT_FOCUS_ORDER: ProductFocusKey[] = [
  "Home",
  "Category",
  "Collection",
  "Product",
  "Others",
];
const PRODUCT_FOCUS_COLOR: Record<ProductFocusKey, string> = {
  Home: "#1D4E89",
  Category: "#0891B2",
  Collection: "#2F6B3A",
  Product: "#B45309",
  Others: "#716D64",
};
function detectProductFocus(name: string | null | undefined): ProductFocusKey {
  const n = (name || "").toUpperCase();
  if (n.includes("HP+") || /(^|[_ +-])HP([_ +-]|$)/.test(n) || n.includes("HOME")) return "Home";
  if (n.includes("CTG") || n.includes("CATEGORY")) return "Category";
  if (n.includes("CLP") || n.includes("COLLECTION")) return "Collection";
  if (n.includes("PDP") || n.includes("VRP") || n.includes("CTP") || n.includes("PRODUCT"))
    return "Product";
  return "Others";
}

type CtypeKey = "IFAD" | "Graphic AD" | "VID" | "STATIC";
/** One inspector column, mirroring Ads Analyse's ColDef so the two
 *  tables behave the same way: pick what you want to see, filter on a
 *  rule set, read a wide row.
 *
 *  BASIS matters and is printed in the header. The date filter can only
 *  scope what insights_daily_by_ad reliably carries -- spend,
 *  impressions, purchases, conv value, NCP and FTEWV. Clicks, reach,
 *  ATC, checkouts, Shopify and the video counters are lifetime, so every
 *  ratio built from them is computed from lifetime inputs on BOTH sides
 *  rather than mixing a windowed numerator into a lifetime denominator.
 *  That mix is what once rendered a 90% hook rate where the truth was
 *  9.1%. */
type AssetColDef = {
  key: string;
  header: string;
  group: string;
  /** Lifetime columns are marked in the picker and header tooltip. */
  lifetime?: boolean;
  /** Header tooltip, for a column whose provenance is not obvious. */
  title?: string;
  defaultVisible?: boolean;
  align?: "left" | "right";
  render: (r: CreativeTestingRow) => React.ReactNode;
};

const num = (n: number | null | undefined) =>
  n === null || n === undefined ? "—" : Math.round(n).toLocaleString("en-IN");
const pctOf = (n: number | null | undefined, digits = 2) =>
  n === null || n === undefined ? "—" : n.toFixed(digits) + "%";
const yn = (b: boolean | null | undefined) =>
  b === null || b === undefined ? "—" : b ? "Yes" : "No";

/** Every column the asset table can show. The first fifteen are the
 *  set that was always here and stay visible by default; the rest are
 *  the Ads Analyse inspector rolled up to the asset.
 *
 *  `lifetime: true` marks a column the date filter CANNOT scope, because
 *  the daily insights table has no usable source for it. Those four are
 *  link clicks, thruplays, outbound clicks and post engagements -- the
 *  fields only entered the Meta fetch on 2026-09-17. Showing them
 *  windowed would render a near-empty number that reads as a collapse,
 *  so they are lifetime and say so.
 *
 *  No campaign or ad-set column: an asset runs across many of both, so
 *  the counts are what carry meaning. */
/** What each bucket actually counts, in the words of the rule that
 *  computes it. These sat in `title` attributes, which meant the
 *  definition only existed if you happened to hover -- and the 50k rule
 *  in particular is not guessable from the label. */
/** Plain-language definition behind each tab's (i).
 *
 *  `rule` used to restate the SQL. It now says the same thing in words
 *  a non-technical reader can act on -- the editable numbers live in
 *  the threshold panel, and the fixed ones are spelled out where they
 *  matter. */
const BUCKET_INFO: Record<string, { what: string; rule: string; note?: string }> = {
  not_matched: {
    what: "Creatives made in these dates whose id never appeared in an ad name.",
    rule: "The asset has a link, and no ad name anywhere contains its identifier. Same rule as the Untested Assets tab — this whole section is built on ad_asset_map, which ties an asset to an ad only when the asset's own id is written into that ad's name.",
    note: "NOT proof the creative was never run. It is proof we cannot SEE it running: an ad built from this creative but named without its id is invisible to every number on this page, and lands here. So this tile counts two different things at once — a genuine backlog, and ads that were named carelessly. The split between them cannot be read off the screen. The dates also differ from New creatives, and have to: that tile counts the day a creative first went live, and a creative with no matched ad has no ad date, so the day it was made is the only one it has. The backlog line ignores dates entirely.",
  },
  all: {
    what: "Every creative that was put into a new ad during the dates you picked.",
    rule: "At least one of its ads was built inside these dates.",
    note: "A creative that only kept running older ads will not appear. This counts what was newly tested, not everything that spent money.",
  },
  new: {
    what: "A creative being tested for the very first time.",
    rule: "Its earliest real ad went live inside these dates. Duplicated ads do not count as a first test.",
    note: "Based on when it first ran on Meta, not on when the creative was made — those can be months apart.",
  },
  historical_discarded: {
    what: "Tested before, and still never seen by enough people to judge it.",
    rule: "Not a first test, and across every ad it has ever run it still has not reached 50,000 views.",
    note: "Counts its whole history, not just these dates — the question is whether it ever had a fair run, and a few weeks cannot answer that.",
  },
  refresh_discarded: {
    what: "Tested before, and seen by enough people for its numbers to mean something.",
    rule: "Not a first test, and across all its ads it has passed 50,000 views.",
    note: "Being here is not a bad result. It only means the creative got a fair run — many in this group are winners.",
  },
};

/** A small \u24d8 that opens the definition. Stops propagation so clicking
 *  it never also switches the tab underneath. */
function InfoDot({ id }: { id: string }) {
  const [open, setOpen] = useState(false);
  const info = BUCKET_INFO[id];
  if (!info) return null;
  return (
    <span className="relative inline-block align-middle">
      {/* A <span role="button">, NOT a <button>: this sits inside the
          tab's own <button>, and nesting them is invalid HTML that React
          refuses to hydrate ("<button> cannot be a descendant of
          <button>"). Keyboard support is wired by hand to keep what the
          real element gave for free. */}
      <span
        role="button"
        tabIndex={0}
        aria-label="What this counts"
        aria-expanded={open}
        onClick={(e) => {
          e.stopPropagation();
          setOpen((v) => !v);
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            e.stopPropagation();
            setOpen((v) => !v);
          }
        }}
        className="ml-0.5 inline-flex h-[18px] w-[18px] cursor-pointer items-center justify-center rounded-full border font-semibold leading-none transition-colors hover:brightness-95"
        style={{
          borderColor: open ? CT.ink : CT.muted,
          color: open ? theme.bgWhite : CT.ink,
          backgroundColor: open ? CT.ink : theme.bgWhite,
          fontSize: "11px",
        }}
      >
        i
      </span>
      {open && (
        <>
          {/* Click-away. Fixed and behind the panel, so anywhere outside
              closes it without each tab needing its own handler. */}
          <span
            className="fixed inset-0 z-20"
            onClick={(e) => {
              e.stopPropagation();
              setOpen(false);
            }}
          />
          <span
            onClick={(e) => e.stopPropagation()}
            className="absolute left-0 top-6 z-30 block w-80 rounded-lg border p-3 text-left normal-case shadow-xl"
            style={{
              borderColor: CT.border,
              // Explicit, not a utility: this panel sits over the table
              // and over other tiles, and anything less than fully
              // opaque let their numbers read through the definition.
              backgroundColor: theme.bgWhite,
              letterSpacing: "normal",
            }}
          >
            <span className="block text-[12px] leading-relaxed" style={{ color: CT.ink }}>
              {info.what}
            </span>
            <span
              className="mt-2 block rounded bg-bg-muted px-2 py-1 font-mono text-[10.5px] leading-relaxed"
              style={{ color: CT.muted }}
            >
              {info.rule}
            </span>
            {info.note && (
              <span className="mt-2 block text-[11px] leading-relaxed" style={{ color: CT.muted }}>
                {info.note}
              </span>
            )}
          </span>
        </>
      )}
    </span>
  );
}

/** The creative's production date.
 *
 *  It comes from the asset register, and the register does not always
 *  carry one: 62 of 1,588 graphic rows have a blank asset_date (the
 *  whole GAD-Dec and GAD-Jun batches among them), and some assets --
 *  ITE-FEB-25, ITE-SEP-273 -- have no register row at all. Those
 *  rendered as an em dash, which reads as "this creative has no date"
 *  when the truth is "nobody filled it in upstream".
 *
 *  So fall back to the day it was first put in the air. Marked with ~
 *  and explained on hover, never silently: a derived date must not be
 *  mistakable for a recorded one. */
function CreatedCell({ r }: { r: CreativeTestingRow }) {
  if (r.asset_created) {
    return <span className="text-[12px] text-text-tertiary">{r.asset_created}</span>;
  }
  const launched = r.first_original_ad_date ?? r.first_ad_date;
  if (!launched) return <span className="text-[12px] text-text-tertiary">—</span>;
  return (
    <span
      className="cursor-help text-[12px] italic text-text-tertiary"
      title={`No production date on record for ${r.asset_id}. Showing when it was `
           + `first put in the air (${launched}) instead.`}
    >
      ~{launched}
    </span>
  );
}

const ASSET_COLUMNS: AssetColDef[] = [
  // ---- Identity -----------------------------------------------------
  { key: "preview_thumb", header: "Preview", group: "Identity", defaultVisible: true,
    render: (r) => <AssetPreviewCell asset={r} /> },
  { key: "asset_id", header: "Asset", group: "Identity", defaultVisible: true,
    render: (r) => (
      <span className="font-mono text-[12px]">
        {r.asset_id}
        {r.name_conflict && (
          <span className="ml-1 rounded border border-border-primary bg-warning-bg px-1 text-[10px] text-warning-text"
                title="An ad naming this asset also names another one.">⚠</span>
        )}
      </span>
    ) },
  { key: "ad_preview", header: "Ad preview", group: "Identity", defaultVisible: true,
    render: (r) => <AdPreviewLinks adId={r.preview_ad_id} url={r.ad_preview_url} /> },
  { key: "destination", header: "Website destination", group: "Identity", defaultVisible: true,
    render: (r) => (
      <span className="block max-w-[20rem] truncate">
        <DestinationLink adId={r.preview_ad_id} url={r.destination_url} />
      </span>
    ) },
  { key: "media", header: "Media", group: "Identity", defaultVisible: true,
    render: (r) => {
      const mm = r.media ? MEDIA_META[r.media] : null;
      return mm ? (
        <span
          className={`inline-flex w-fit items-center gap-1 whitespace-nowrap rounded
                      border px-1.5 py-0.5 align-middle text-[11px] leading-none ${mm.cls}`}
        >
          {mm.icon}
          {mm.label}
        </span>
      ) : null;
    } },
  { key: "kind", header: "Kind", group: "Identity", defaultVisible: true,
    render: (r) => r.kind === "new" ? (
      <span className="rounded border border-border-primary bg-success-bg px-1.5 py-0.5 text-[11px] text-success-text">New</span>
    ) : (
      <span className="rounded border border-border-primary bg-warning-bg px-1.5 py-0.5 text-[11px] text-warning-text"
            title={`Reused ${r.iteration_count}× beyond its first outing`}>Iter ×{r.iteration_count}</span>
    ) },
  { key: "category", header: "Category", group: "Identity", defaultVisible: true,
    render: (r) => {
      const cat = (r.category ?? "Discarded") as CategoryKey;
      return <span className="text-[11px] font-medium" style={{ color: CAT_ACCENT[cat] }}>{cat}</span>;
    } },
  { key: "sample_ad_name", header: "Sample ad name", group: "Identity",
    render: (r) => (
      <span className="block max-w-[22rem] truncate text-[12px]" title={r.sample_ad_name ?? ""}>
        {r.sample_ad_name ?? "—"}
      </span>
    ) },
  { key: "account_name", header: "Account", group: "Identity",
    render: (r) => <span className="text-[12px]">{r.account_name ?? "—"}</span> },

  // ---- Timeline -----------------------------------------------------
  // The headline date: when this creative went live on Meta INSIDE the
  // selected range. An asset first tested in 2025 and put back up this
  // week reads this week, because this week is what the window asks
  // about. Matches Meta Ads Manager's "Date created" for that ad.
  { key: "launched_in_window", header: "Launched", group: "Timeline", defaultVisible: true, align: "right",
    title: "When this creative went live on Meta within the selected dates — the "
         + "first ad carrying it that was built in the range. This is the date "
         + "Meta Ads Manager shows as \u201cDate created\u201d for that ad.",
    render: (r) => (
      <span className="text-[12px] text-text-tertiary">{r.launched_in_window ?? "—"}</span>
    ) },
  // Off by default now. It answers "when was the creative made", which
  // is a different event -- an influencer post dates to the day it went
  // up on Instagram, months before any ad carried it.
  { key: "asset_created", header: "Asset created", group: "Timeline", align: "right",
    title: "When the CREATIVE was made — production date for a video, asset date "
         + "for a graphic, the day it went up for an influencer post. This is NOT "
         + "Meta's \u201cDate created\u201d, which is when the ad was built: that is "
         + "the \u201cFirst ad live\u201d column. Where the register carries no date, "
         + "the first launch date stands in, prefixed with ~.",
    render: (r) => <CreatedCell r={r} /> },
  // On by default: without it the only date on screen was the asset's,
  // which is not the number Meta shows, and the table read as wrong
  // whenever the two diverged.
  { key: "first_ad_date", header: "First ad ever", group: "Timeline", defaultVisible: true, align: "right",
    title: "The earliest ad carrying this creative, across all time. Differs from "
         + "\u201cLaunched\u201d when the asset is being retested: first run in 2025, "
         + "back up this week.",
    render: (r) => <span className="text-[12px] text-text-tertiary">{r.first_ad_date ?? "—"}</span> },
  { key: "last_ad_date", header: "Last ad", group: "Timeline", align: "right",
    render: (r) => <span className="text-[12px] text-text-tertiary">{r.last_ad_date ?? "—"}</span> },

  // ---- Volume -------------------------------------------------------
  { key: "ads", header: "Ads", group: "Volume", defaultVisible: true, align: "right",
    render: (r) => <>{r.ads}</> },
  { key: "copy_ads", header: "Copies", group: "Volume", defaultVisible: true, align: "right",
    render: (r) => <span className="text-text-tertiary">{r.copy_ads}</span> },
  { key: "ads_in_window", header: "Ads in window", group: "Volume", align: "right",
    render: (r) => <>{r.ads_in_window}</> },
  { key: "campaigns", header: "Campaigns", group: "Volume", align: "right",
    render: (r) => <span title="Distinct campaigns this asset has run across">{r.campaigns ?? "—"}</span> },
  { key: "adsets", header: "Ad sets", group: "Volume", align: "right",
    render: (r) => <span title="Distinct ad sets this asset has run across">{r.adsets ?? "—"}</span> },
  { key: "any_active", header: "Any active", group: "Volume", align: "right",
    render: (r) => <>{yn(r.any_active)}</> },

  // ---- Delivery -----------------------------------------------------
  { key: "spend", header: "Spend", group: "Delivery", defaultVisible: true, align: "right",
    render: (r) => <>{fmtMoney(r.spend)}</> },
  { key: "impressions", header: "Impressions", group: "Delivery", align: "right",
    render: (r) => <>{num(r.impressions)}</> },
  { key: "reach_upper", header: "Reach (upper)", group: "Delivery", align: "right",
    render: (r) => <span title="Sum across ads. Reach does not de-duplicate people between ads of the same asset, so this is an upper bound.">{num(r.reach_upper)}</span> },
  { key: "frequency_upper", header: "Freq. (lower)", group: "Delivery", align: "right",
    render: (r) => <span title="Impressions ÷ upper-bound reach, so the true frequency is at least this.">{fmtNum(r.frequency_upper)}</span> },
  { key: "cost_per_1000", header: "CPM", group: "Delivery", align: "right",
    render: (r) => <>{fmtMoney(r.cost_per_1000)}</> },
  { key: "link_clicks", header: "Link clicks", group: "Delivery", align: "right",
    render: (r) => <>{num(r.link_clicks)}</> },
  { key: "ctr_pct", header: "CTR", group: "Delivery", align: "right",
    render: (r) => <>{pctOf(r.ctr_pct)}</> },
  { key: "cpc_link", header: "CPC", group: "Delivery", align: "right",
    render: (r) => <>{fmtMoney(r.cpc_link)}</> },

  // ---- Funnel -------------------------------------------------------
  { key: "atc_count", header: "Add to cart", group: "Funnel", align: "right",
    render: (r) => <>{num(r.atc_count)}</> },
  { key: "ci_count", header: "Checkouts", group: "Funnel", align: "right",
    render: (r) => <>{num(r.ci_count)}</> },
  { key: "atc_lc_pct", header: "ATC / click", group: "Funnel", align: "right",
    render: (r) => <>{pctOf(r.atc_lc_pct)}</> },
  { key: "ci_atc_pct", header: "Checkout / ATC", group: "Funnel", align: "right",
    render: (r) => <>{pctOf(r.ci_atc_pct)}</> },
  { key: "checkout_compl_pct", header: "Purchase / checkout", group: "Funnel", align: "right",
    render: (r) => <>{pctOf(r.checkout_compl_pct)}</> },
  { key: "cr_lc_pct", header: "CR / click", group: "Funnel", align: "right",
    render: (r) => <>{pctOf(r.cr_lc_pct)}</> },
  { key: "engagement_count", header: "Engagements", group: "Funnel", lifetime: true, align: "right",
    render: (r) => <>{num(r.engagement_count)}</> },

  // ---- Meta outcome -------------------------------------------------
  { key: "purchases", header: "Purch.", group: "Meta outcome", defaultVisible: true, align: "right",
    render: (r) => <>{fmtCompact(r.purchases)}</> },
  { key: "conv_value", header: "Conv. value", group: "Meta outcome", align: "right",
    render: (r) => <>{fmtMoney(r.conv_value)}</> },
  { key: "roas", header: "ROAS", group: "Meta outcome", defaultVisible: true, align: "right",
    render: (r) => <>{fmtNum(r.roas)}</> },
  { key: "ncp_count", header: "NCP", group: "Meta outcome", align: "right",
    render: (r) => <>{num(r.ncp_count)}</> },
  { key: "cost_per_ncp", header: "₹/NCP", group: "Meta outcome", defaultVisible: true, align: "right",
    render: (r) => <>{fmtMoney(r.cost_per_ncp)}</> },
  { key: "ftewv_count", header: "FTEWV", group: "Meta outcome", align: "right",
    render: (r) => <>{num(r.ftewv_count)}</> },
  { key: "cost_per_ftewv", header: "₹/FTEWV", group: "Meta outcome", defaultVisible: true, align: "right",
    render: (r) => <>{fmtMoney(r.cost_per_ftewv)}</> },
  { key: "pct_reach_ftewv", header: "FTEWV / reach", group: "Meta outcome", align: "right",
    render: (r) => <>{pctOf(r.pct_reach_ftewv)}</> },
  { key: "profit_efficiency", header: "Profit eff.", group: "Meta outcome", align: "right",
    render: (r) => <>{fmtMoney(r.profit_efficiency)}</> },
  { key: "contrib_margin_pct", header: "Contrib. margin", group: "Meta outcome", align: "right",
    render: (r) => <>{pctOf(r.contrib_margin_pct)}</> },

  // ---- Shopify ------------------------------------------------------
  { key: "shopify_orders", header: "Shopify orders", group: "Shopify", align: "right",
    render: (r) => <>{num(r.shopify_orders)}</> },
  { key: "shopify_revenue", header: "Shopify revenue", group: "Shopify", align: "right",
    render: (r) => <>{fmtMoney(r.shopify_revenue)}</> },
  { key: "shopify_roas", header: "Shopify ROAS", group: "Shopify", align: "right",
    render: (r) => <>{fmtNum(r.shopify_roas)}</> },
  { key: "cost_per_shopify_order", header: "₹/Shopify order", group: "Shopify", align: "right",
    render: (r) => <>{fmtMoney(r.cost_per_shopify_order)}</> },
  { key: "meta_shop_diff_pct", header: "Meta vs Shopify", group: "Shopify", align: "right",
    render: (r) => <>{pctOf(r.meta_shop_diff_pct)}</> },

  // ---- Video --------------------------------------------------------
  { key: "three_sec_plays", header: "3-sec plays", group: "Video", align: "right",
    render: (r) => <>{num(r.three_sec_plays)}</> },
  { key: "thruplays", header: "ThruPlays", group: "Video", lifetime: true, align: "right",
    render: (r) => <>{num(r.thruplays)}</> },
  { key: "outbound_clicks", header: "Outbound clicks", group: "Video", lifetime: true, align: "right",
    render: (r) => <>{num(r.outbound_clicks)}</> },
  { key: "post_engagements", header: "Post engagements", group: "Video", lifetime: true, align: "right",
    render: (r) => <>{num(r.post_engagements)}</> },

  // ---- Verdict flags ------------------------------------------------
  { key: "f1_pass", header: "F1", group: "Verdict", align: "right", render: (r) => <>{yn(r.f1_pass)}</> },
  { key: "f2_pass", header: "F2", group: "Verdict", align: "right", render: (r) => <>{yn(r.f2_pass)}</> },
  { key: "f3_pass", header: "F3", group: "Verdict", align: "right", render: (r) => <>{yn(r.f3_pass)}</> },
  { key: "f4_pass", header: "F4", group: "Verdict", align: "right", render: (r) => <>{yn(r.f4_pass)}</> },

  // ---- Lifetime reference -------------------------------------------
  { key: "spend_lifetime", header: "Spend (life)", group: "Lifetime", lifetime: true, align: "right",
    render: (r) => <>{fmtMoney(r.spend_lifetime)}</> },
  { key: "impressions_lifetime", header: "Impressions (life)", group: "Lifetime", lifetime: true, align: "right",
    render: (r) => <>{num(r.impressions_lifetime)}</> },
  { key: "purchases_lifetime", header: "Purch. (life)", group: "Lifetime", lifetime: true, align: "right",
    render: (r) => <>{fmtCompact(r.purchases_lifetime)}</> },
];

const ASSET_COL_GROUPS = Array.from(new Set(ASSET_COLUMNS.map((c) => c.group)));
const DEFAULT_HIDDEN = new Set(
  ASSET_COLUMNS.filter((c) => !c.defaultVisible).map((c) => c.key),
);

/** Fields the asset-grain multi-filter offers. Mirrors _CT_MF_FIELDS on
 *  the API -- a field missing there is silently skipped, so the two
 *  lists have to agree. */
const ASSET_FILTER_FIELDS = [
  { key: "asset_id", label: "Asset ID" },
  { key: "ad_name", label: "Ad Name" },
  { key: "media", label: "Media" },
  { key: "category", label: "Category" },
  { key: "kind", label: "Kind" },
  { key: "account_name", label: "Account" },
  { key: "launched_in_window", label: "Launched (in range)" },
];

const CTYPES: CtypeKey[] = ["IFAD", "Graphic AD", "VID", "STATIC"];
const CREATIVE_FOCUS_COLOR: Record<string, string> = {
  IFAD: "#7C3AED",
  "Graphic AD": "#B45309",
  VID: "#0891B2",
  STATIC: "#716D64",
};
/** Asset media is a stronger signal than the ad name here — the asset
 *  register already knows what kind of thing it is. Fall back to CTD's
 *  ad-name classifier only when media is missing. */
function detectCtype(row: CreativeTestingRow): CtypeKey {
  if (row.media === "influencer") return "IFAD";
  if (row.media === "graphic") return "Graphic AD";
  if (row.media === "video") return "VID";
  const n = (row.sample_ad_name || "").toUpperCase();
  if (n.includes("IFAD")) return "IFAD";
  if (n.includes("GAD")) return "Graphic AD";
  if (n.includes("STATIC") || n.includes("_ST_") || n.includes("+ST+")) return "STATIC";
  return "VID";
}

function iso(d: Date) {
  return d.toISOString().slice(0, 10);
}
// Spend split: three creative types by three test sets.
const SPLIT_MEDIA = [
  { key: "graphic", label: "GAD", color: theme.infoMid },
  { key: "video", label: "Video", color: theme.warningMid },
  { key: "influencer", label: "SIF", color: theme.accentPurple },
] as const;
const SPLIT_KINDS = [
  { key: "new", label: "New creatives" },
  { key: "historical_discarded", label: "Historical Discarded" },
  { key: "refresh_discarded", label: "Retested" },
] as const;

/** Where the window's spend went: creative type by test set, with how
 *  many creatives spent and how many did not, each as a share of
 *  everything Meta spent in the same dates. Built from the rows already
 *  on screen, so it follows the filters above it. */
function SpendSplit({ rows, metaSpend, matchedSpend, from, to }: {
  rows: CreativeTestingRow[]; metaSpend: number; matchedSpend: number; from: string; to: string;
}) {
  const [mode, setMode] = useState<"spend" | "count">("spend");
  const cell = useMemo(() => {
    const m = new Map<string, { spend: number; spent: number; idle: number }>();
    for (const r of rows) {
      const s = r.spend ?? 0;
      for (const k of [`${r.kind}|${r.media}`, `${r.kind}|all`, `all|${r.media}`, "all|all"]) {
        const c = m.get(k) ?? { spend: 0, spent: 0, idle: 0 };
        c.spend += s;
        if (s > 0) c.spent += 1; else c.idle += 1;
        m.set(k, c);
      }
    }
    return (kind: string, media: string) => m.get(`${kind}|${media}`) ?? { spend: 0, spent: 0, idle: 0 };
  }, [rows]);
  if (!rows.length) return null;

  const pctOf = (v: number, total: number) => (total > 0 ? `${(v / total * 100).toFixed(1)}%` : "—");
  const share = (v: number) => pctOf(v, metaSpend);
  const all = cell("all", "all");
  const allCount = all.spent + all.idle;
  // Matched elsewhere: on a registered creative that has no new ad in these dates.
  const elsewhere = Math.max(matchedSpend - all.spend, 0);
  const unmatched = Math.max(metaSpend - Math.max(matchedSpend, all.spend), 0);
  const bySpend = mode === "spend";
  const segments = bySpend
    ? [
        ...SPLIT_MEDIA.map((md) => ({ label: md.label, color: md.color as string, value: cell("all", md.key).spend })),
        { label: "Matched, not in this section", color: theme.textTertiary as string, value: elsewhere },
        { label: "Not matched to a creative", color: theme.borderPrimary as string, value: unmatched },
      ]
    : SPLIT_MEDIA.map((md) => {
        const c = cell("all", md.key);
        return { label: md.label, color: md.color as string, value: c.spent + c.idle };
      });
  const segTotal = bySpend ? metaSpend : allCount;
  const segText = (v: number) => (bySpend ? fmtMoney(v) : v.toLocaleString("en-IN"));
  const cols = [...SPLIT_MEDIA.map((md) => ({ key: md.key as string, label: md.label, color: md.color as string })),
                { key: "all", label: "All types", color: "" }];
  const lines = [...SPLIT_KINDS.map((k) => ({ key: k.key as string, label: k.label })),
                 { key: "all", label: "All tested" }];
  const tiles: [string, string, string][] = [
    ["Total Meta spend", fmtMoney(metaSpend), "everything Meta spent in these dates"],
    ["Matched to a creative", fmtMoney(matchedSpend), `${share(matchedSpend)} of Meta spend`],
    ["In this section", fmtMoney(all.spend), `${share(all.spend)} of Meta spend`],
    ["Not matched", fmtMoney(unmatched), `${share(unmatched)} of Meta spend`],
  ];

  return (
    <div className="mt-4 rounded-md border border-border-soft bg-bg-white p-4">
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <div className="text-[11px] text-text-tertiary">{from} to {to} · follows the filters above</div>
        <div className="flex overflow-hidden rounded border border-border-soft text-[12px]" role="group" aria-label="Show spend or count">
          {(["spend", "count"] as const).map((m) => (
            <button key={m} type="button" onClick={() => setMode(m)} aria-pressed={mode === m}
                    className={`px-3 py-1 ${mode === m ? "bg-text-primary text-bg-white" : "text-text-secondary"}`}>
              {m === "spend" ? "Spend" : "Count"}
            </button>
          ))}
        </div>
      </div>

      <div className="mt-3 grid grid-cols-2 gap-3 md:grid-cols-4">
        {tiles.map(([label, value, sub]) => (
          <div key={label} className="rounded border border-border-soft px-3 py-2">
            <div className="text-[11px] uppercase tracking-wide text-text-tertiary">{label}</div>
            <div className="text-[16px] font-semibold tabular-nums text-text-primary">{value}</div>
            <div className="text-[11px] text-text-secondary">{sub}</div>
          </div>
        ))}
      </div>

      {/* Spend: the whole of Meta's spend. Count: the creatives in this section. */}
      <div className="mt-3 flex h-3 w-full gap-[2px] overflow-hidden rounded" role="img"
           aria-label={segments.map((s) => `${s.label} ${pctOf(s.value, segTotal)}`).join(", ")}>
        {segments.filter((s) => s.value > 0).map((s) => (
          <div key={s.label} title={`${s.label}: ${segText(s.value)} · ${pctOf(s.value, segTotal)}`}
               style={{ backgroundColor: s.color, flexGrow: s.value, flexBasis: 0, minWidth: 3 }} />
        ))}
      </div>
      <div className="mt-2 flex flex-wrap gap-x-5 gap-y-1 text-[11.5px] text-text-secondary">
        {segments.map((s) => (
          <span key={s.label} className="flex items-center gap-1.5">
            <i className="inline-block h-2.5 w-2.5 rounded-sm" style={{ backgroundColor: s.color }} />
            {s.label} <b className="tabular-nums text-text-primary">{segText(s.value)}</b> · {pctOf(s.value, segTotal)}
          </span>
        ))}
      </div>

      <div className="mt-4 overflow-x-auto">
        <table className="w-full border-collapse text-[12.5px]">
          <thead>
            <tr className="text-left text-[11px] uppercase tracking-wide text-text-tertiary">
              <th className="border-b border-border-soft px-3 py-2 font-medium">Set</th>
              {cols.map((c) => (
                <th key={c.key} className="border-b border-l border-border-soft px-3 py-2 text-right font-medium">
                  {c.color && <i className="mr-1.5 inline-block h-2.5 w-2.5 rounded-sm" style={{ backgroundColor: c.color }} />}
                  {c.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {lines.map((ln) => (
              <tr key={ln.key} className={ln.key === "all" ? "bg-bg-muted font-semibold" : ""}>
                <td className="border-b border-border-soft px-3 py-2 align-top">{ln.label}</td>
                {cols.map((c) => {
                  const v = cell(ln.key, c.key);
                  const n = v.spent + v.idle;
                  return (
                    <td key={c.key} className="border-b border-l border-border-soft px-3 py-2 text-right align-top tabular-nums">
                      {bySpend ? (
                        <div>{fmtMoney(v.spend)} <span className="font-normal text-text-tertiary">· {share(v.spend)}</span></div>
                      ) : (
                        <div>{n.toLocaleString("en-IN")} <span className="font-normal text-text-tertiary">· {pctOf(n, allCount)}</span></div>
                      )}
                      <div className="text-[11px] font-normal text-text-secondary">
                        {v.spent} with spend · {v.idle} without
                      </div>
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="mt-2 text-[11px] text-text-tertiary">
        {bySpend ? "% is the share of all Meta spend in these dates." : "% is the share of the creatives in this section."}{" "}
        Matched means the ad carries a registered creative id. A creative counts as “without spend” when none of its ads spent in the window.
      </div>
    </div>
  );
}

function fmtMoney(n: number | null | undefined) {
  if (n === null || n === undefined) return "—";
  return "₹" + Math.round(n).toLocaleString("en-IN");
}
function fmtCompact(n: number | null | undefined) {
  if (n === null || n === undefined || Number.isNaN(n)) return "—";
  // Full figures, Indian grouping. These used to abbreviate to Cr / L / K,
  // which reads fine in a headline and badly everywhere else: 1.27Cr hides
  // the difference between 1,27,11,045 and 1,27,49,980, and those are the
  // comparisons this table exists to make. Charts pass their own axis
  // formatter, so nothing here widens an axis label.
  return Math.round(n).toLocaleString("en-IN");
}
function fmtNum(n: number | null | undefined, digits = 2) {
  if (n === null || n === undefined) return "—";
  return n.toFixed(digits);
}
function pct(num: number, den: number): string {
  if (!den) return "—";
  return ((num / den) * 100).toFixed(2) + "%";
}

/* ── the asset card ──────────────────────────────────────────────── */

/** One figure on an asset card. Label above, figure below, no box. */
function CardFigure({ label, value, tone }: { label: string; value: string; tone?: "bad" }) {
  return (
    <div className="min-w-0">
      <span className="block text-[9.5px] font-semibold uppercase tracking-[0.07em] text-text-tertiary">
        {label}
      </span>
      <span
        className={`block truncate font-mono text-[13.5px] tabular-nums ${
          tone === "bad" ? "text-error-text" : "text-text-primary"
        }`}
      >
        {value}
      </span>
    </div>
  );
}

/**
 * The asset, as a card: preview, id, verdict, four figures.
 *
 * Four, not fourteen. The table behind the Table switch still carries
 * every column — this is the view you scan, and a scan that has to read
 * fourteen numbers per asset is a table with worse alignment. Spend
 * says how much was risked, ROAS and Cost/NCP say what came back, NCP
 * says on how many new customers. Everything else is one click away.
 *
 * A card is the one place on this surface that keeps its edge: a media
 * tile with no border bleeds into the next one.
 */
function AssetCard({ r, onOpen }: { r: CreativeTestingRow; onOpen: () => void }) {
  const cat = (r.category ?? "Discarded") as CategoryKey;
  return (
    <article data-asset={r.asset_id}
      title={
        `${r.asset_id} · ${cat}\n` +
        `${r.media ?? "unknown media"} · ${r.kind === "new" ? "New" : `Iteration ×${r.iteration_count}`}` +
        ` · ${r.ads} ad${r.ads === 1 ? "" : "s"} (${r.copy_ads} copies)\n` +
        `Launched in window ${r.launched_in_window ?? "—"} · first ad ever ${r.first_ad_date ?? "—"}\n` +
        `${r.account_name ?? "no account"}\n` +
        `Impressions ${num(r.impressions)} · FTEWV ${num(r.ftewv_count)} · ₹/FTEWV ${fmtMoney(r.cost_per_ftewv)}\n` +
        `Open the ads behind this asset`
      }
      className="flex flex-col overflow-hidden border border-border-primary bg-bg-white text-left transition-colors hover:border-text-primary"
    >
      <AssetPreviewCell asset={r} variant="card" />
      <button type="button" onClick={onOpen} aria-label={`View ads for asset ${r.asset_id}`} className="flex flex-1 flex-col text-left hover:bg-bg-surface focus-visible:outline-2 focus-visible:outline-text-primary">
        <div className="flex flex-col gap-2.5 px-3 py-3">
          <div className="flex items-start justify-between gap-2">
            <span className="min-w-0 break-all font-mono text-[12px] leading-[1.35] text-text-primary">
              {r.asset_id}
              {r.name_conflict && (
                <span
                  className="ml-1 bg-warning-bg px-1 text-[10px] text-warning-text"
                  title="An ad naming this asset also names another one."
                >
                  ⚠
                </span>
              )}
            </span>
            <span
              title={cat}
              className={`shrink-0 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-[0.05em] ${CAT_CHIP[cat]}`}
            >
              {FUNNEL_SHORT[cat]}
            </span>
          </div>
          <div className="grid grid-cols-2 gap-x-3 gap-y-2">
            <CardFigure label="Spend" value={fmtMoney(r.spend)} />
            <CardFigure
              label="ROAS"
              value={fmtNum(r.roas)}
              tone={r.roas !== null && r.roas !== undefined && r.roas < 1 ? "bad" : undefined}
            />
            <CardFigure label="NCP" value={num(r.ncp_count)} />
            <CardFigure
              label="Cost / NCP"
              value={fmtMoney(r.cost_per_ncp)}
              tone={
                r.cost_per_ncp !== null && r.cost_per_ncp !== undefined && r.cost_per_ncp > 525
                  ? "bad"
                  : undefined
              }
            />
          </div>
          <span className="text-xs text-text-link">View ads</span>
        </div>
      </button>
    </article>
  );
}

export function CreativeTesting() {
  const [allRows, setAllRows] = useState<CreativeTestingRow[]>([]);
  const [totals, setTotals] = useState<CreativeTestingTotals | null>(null);
  const [kindCounts, setKindCounts] = useState<Record<string, number>>({});
  const [unmatched, setUnmatched] = useState<Record<string, number>>({});
  const [metaSpend, setMetaSpend] = useState(0);
  const [matchedSpend, setMatchedSpend] = useState(0);
  const [categoryCounts, setCategoryCounts] = useState<Record<string, number>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [defsOpen, setDefsOpen] = useState(false);
  const [openAsset, setOpenAsset] = useState<string | null>(null);
  // Which shape the same rows are read in. Not a filter: it refetches
  // nothing and narrows nothing, so it sits on the title with the other
  // view switches.
  const [view, setView] = useState<"grid" | "table">("grid");

  const [preset, setPreset] = useState("last30");
  // resolvePreset, not a local helper: the picker owns its preset keys
  // ("last30", not "30"), and seeding state with a key it does not
  // recognise leaves its label blank on first paint.
  const initial = resolvePreset("last30");
  const [fromDate, setFromDate] = useState(initial.from);
  const [toDate, setToDate] = useState(initial.to);
  const [kindTab, setKindTab] = useState<KindTab>("all");
  const [hiddenCols, setHiddenCols] = useState<Set<string>>(new Set(DEFAULT_HIDDEN));
  const [showCols, setShowCols] = useState(false);
  const [colSearch, setColSearch] = useState("");
  const [multiFilter, setMultiFilter] = useState<MultiFilterState | null>(null);
  const visibleCols = ASSET_COLUMNS.filter((c) => !hiddenCols.has(c.key));
  const [media, setMedia] = useState<MediaKey | "">("");
  const [category, setCategory] = useState<CategoryKey | "">("");
  const [search, setSearch] = useState("");
  const debouncedSearch = useDebouncedValue(search.trim());
  const [page, setPage] = useState(0);

  const filters = useMemo(
    () => ({
      from_date: fromDate,
      to_date: toDate,
      kind: kindTab === "all" ? undefined : kindTab,
      multi_filter: multiFilter ? JSON.stringify(multiFilter) : undefined,
      media: media || undefined,
      category: category || undefined,
      search: debouncedSearch || undefined,
    }),
    [fromDate, toDate, kindTab, media, category, debouncedSearch, multiFilter],
  );

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    setPage(0);
    fetchCreativeTesting({ ...filters, sort: "spend" })
      .then((res) => {
        if (cancelled) return;
        setAllRows(res.rows);
        setTotals(res.totals);
        setKindCounts(res.kind_counts);
        setUnmatched(res.unmatched_counts ?? {});
        setMetaSpend(res.meta_total_spend ?? 0);
        setMatchedSpend(res.meta_matched_spend ?? 0);
        setCategoryCounts(res.category_counts);
      })
      .catch((e) => {
        if (cancelled) return;
        setError(
          e instanceof ApiError
            ? e.message
            : "Could not reach the backend. Is it running, and is NEXT_PUBLIC_API_BASE_URL correct?",
        );
      })
      .finally(() => !cancelled && setLoading(false));
    return () => {
      cancelled = true;
    };
  }, [filters]);

  const newCount = kindCounts.new ?? 0;
  const histCount = kindCounts.historical_discarded ?? 0;
  const refreshCount = kindCounts.refresh_discarded ?? 0;
  // Windowed, like the tiles beside it. The media keys count assets MADE
  // inside the picked dates whose id never appears in an ad name;
  // `backlog` is the same test without the date bound.
  //
  // "Never appears in an ad name" is NOT "never ran". ad_asset_map ties
  // an asset to an ad only when the asset's own id is written into that
  // ad's name, so a creative that ran under a carelessly named ad counts
  // here too.
  const unmatchedInWindow =
    (unmatched.video ?? 0) + (unmatched.graphic ?? 0) + (unmatched.influencer ?? 0);
  const unmatchedBacklog = unmatched.backlog ?? 0;

  // ── funnel + focus strips, derived over the full row set ──────────
  const derived = useMemo(() => {
    const funnel: Record<string, Record<string, number>> = {};
    for (const ct of CTYPES) {
      funnel[ct] = {};
      for (const c of CATEGORY_ORDER) funnel[ct][c] = 0;
    }
    const productFocus: Record<ProductFocusKey, number> = {
      Home: 0,
      Category: 0,
      Collection: 0,
      Product: 0,
      Others: 0,
    };
    const creativeFocus: Record<string, number> = {};
    const spendByCat: Record<string, number> = {};
    for (const r of allRows) {
      const ct = detectCtype(r);
      const cat = (r.category ?? "Discarded") as CategoryKey;
      if (funnel[ct] && cat in funnel[ct]) funnel[ct][cat] += 1;
      productFocus[detectProductFocus(r.sample_ad_name)] += 1;
      creativeFocus[ct] = (creativeFocus[ct] ?? 0) + 1;
      spendByCat[cat] = (spendByCat[cat] ?? 0) + (r.spend ?? 0);
    }
    return { funnel, productFocus, creativeFocus, spendByCat };
  }, [allRows]);

  const pageRows = allRows.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE);
  // Denominator for the five video rates, and for the chart. Numerator
  // and denominator MUST move together: a lifetime numerator over a
  // windowed denominator once read 90% hook rate where the truth was
  // 9.1%. Both are windowed as of 2026-09-18, when the flatten started
  // extracting reach and clicks from Bronze.
  const imp = totals?.impressions || 0;

  // The table, built here so the view switch can put it in the same
  // slot the card grid occupies rather than four screens below it.
  const tableBlock = (
    <>
      <div className="flex flex-wrap items-center gap-2">
        <button
          onClick={() => setShowCols((v) => !v)}
          className="rounded-md border border-border-primary bg-white px-2.5 py-1.5 text-xs hover:bg-bg-muted"
        >
          ▤ Columns ({visibleCols.length}/{ASSET_COLUMNS.length})
        </button>
        {hiddenCols.size !== DEFAULT_HIDDEN.size && (
          <button
            onClick={() => setHiddenCols(new Set(DEFAULT_HIDDEN))}
            className="rounded-md border border-border-primary bg-white px-2.5 py-1.5 text-xs hover:bg-bg-muted"
          >
            Reset to default
          </button>
        )}
        <span className="text-[11px]" style={{ color: CT.muted }}>
          <span className="opacity-50">∞</span> marks a lifetime metric the date filter cannot scope
        </span>
      </div>

      {showCols && (
        <div className="rounded-lg border bg-white p-3 shadow-sm" style={{ borderColor: CT.border }}>
          <div className="mb-2 flex items-center gap-2">
            <input
              value={colSearch}
              onChange={(e) => setColSearch(e.target.value)}
              placeholder="Find a column…"
              className="w-56 rounded-md border border-border-primary px-2 py-1 text-xs"
            />
            <button
              onClick={() => setHiddenCols(new Set())}
              className="rounded-md border border-border-primary px-2 py-1 text-xs hover:bg-bg-muted"
            >
              Show all
            </button>
            <button
              onClick={() => setHiddenCols(new Set(ASSET_COLUMNS.map((c) => c.key)))}
              className="rounded-md border border-border-primary px-2 py-1 text-xs hover:bg-bg-muted"
            >
              Hide all
            </button>
          </div>
          <div className="grid grid-cols-2 gap-x-6 gap-y-1 sm:grid-cols-3 lg:grid-cols-4">
            {ASSET_COL_GROUPS.map((grp) => {
              const cols = ASSET_COLUMNS.filter(
                (c) => c.group === grp &&
                  c.header.toLowerCase().includes(colSearch.toLowerCase()),
              );
              if (!cols.length) return null;
              return (
                <div key={grp}>
                  <div className="mb-1 text-[10px] font-semibold uppercase tracking-wide"
                       style={{ color: CT.muted }}>
                    {grp}
                  </div>
                  {cols.map((c) => (
                    <label key={c.key} className="flex items-center gap-1.5 py-0.5 text-xs">
                      <input
                        type="checkbox"
                        checked={!hiddenCols.has(c.key)}
                        onChange={() =>
                          setHiddenCols((prev) => {
                            const next = new Set(prev);
                            if (next.has(c.key)) next.delete(c.key);
                            else next.add(c.key);
                            return next;
                          })
                        }
                      />
                      <span>{c.header}</span>
                      {c.lifetime && <span className="opacity-40" title="Lifetime, not windowed">∞</span>}
                    </label>
                  ))}
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* ── asset table ───────────────────────────────────────── */}
      <p className="text-xs" style={{ color: CT.muted }}>
        Ad preview and website links show the ad that spent most in the selected dates. Open a row to see links for every iteration.
      </p>
      <div
        className="overflow-x-auto border bg-white"
        style={{ borderColor: CT.border }}
      >
        <table className="ct-asset-table min-w-full text-sm">
          <thead
            className="text-left text-[10px] font-semibold uppercase tracking-wider"
            style={{ backgroundColor: CT.cream, color: CT.muted }}
          >
            <tr>
              {visibleCols.map((c) => (
                <th
                  key={c.key}
                  className={"px-3 py-2 whitespace-nowrap " + (c.align === "right" ? "text-right" : "")}
                  title={c.lifetime
                    ? "LIFETIME — the date filter cannot scope this metric; no daily source carries it."
                    : c.title}
                >
                  {c.header}
                  {c.lifetime && <span className="ml-1 opacity-50" title="Lifetime, not windowed">∞</span>}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {/* Skeleton rows, not a single "Loading…" line. A 30-day
                window takes seconds to come back, and a one-line message
                made the table look EMPTY rather than busy -- the shape of
                what is coming is the useful signal. */}
            {loading &&
              Array.from({ length: 8 }).map((_, i) => (
                <tr key={`sk-${i}`} className="border-t" style={{ borderColor: CT.border }}>
                  {visibleCols.map((c) => (
                    <td key={c.key} className="px-3 py-2">
                      <div
                        className="h-3 animate-pulse rounded bg-bg-muted"
                        style={{
                          // Vary the width so it reads as content rather
                          // than a progress bar, and keep it stable per
                          // cell so it does not jitter between frames.
                          width: c.align === "right" ? "3.5rem" : "70%",
                          opacity: 1 - i * 0.07,
                        }}
                      />
                    </td>
                  ))}
                </tr>
              ))}
            {!loading && pageRows.length === 0 && (
              <tr>
                <td colSpan={visibleCols.length} className="px-3 py-6 text-center text-text-tertiary">
                  No assets tested in this window.
                </td>
              </tr>
            )}
            {!loading &&
              pageRows.map((r) => {
                return (
                  <tr
                    key={r.asset_id}
                    onClick={() => setOpenAsset(r.asset_id)}
                    title={
                      r.kind === "new"
                        ? "Open this asset's ad"
                        : `Open all ${r.ads} ads for this asset, by iteration`
                    }
                    className="cursor-pointer border-t transition-colors"
                    style={{ borderColor: CT.border }}
                    onMouseEnter={(e) => (e.currentTarget.style.backgroundColor = theme.accentYellowBg)}
                    onMouseLeave={(e) => (e.currentTarget.style.backgroundColor = "")}
                  >
                    {visibleCols.map((c) => (
                      <td
                        key={c.key}
                        className={"px-3 py-2 " + (c.align === "right" ? "text-right" : "")}
                      >
                        {c.render(r)}
                      </td>
                    ))}
                  </tr>
                );
              })}
          </tbody>
        </table>
      </div>
    </>
  );

  return (
    <div className="space-y-3" style={{ backgroundColor: CT.cream }}>
      {/* ── page header ───────────────────────────────────────── */}
      {/* The standing subtitle ("uniquely tested assets · powered by
          ad_asset_map") said where the data comes from, which is a Help
          question, not a thing to re-read daily. The ? leads there. */}
      <SectionHeader title="Creative Testing" helpId="verdicts">
          <Segmented
            options={[
              { value: "grid", label: "Grid", title: "Every asset as a card: preview, verdict, and the four figures that decide it." },
              { value: "table", label: "Table", title: "The same assets as rows, with every column the inspector offers." },
            ]}
            value={view}
            onChange={(v) => setView(v as "grid" | "table")}
          />
          <button
            onClick={() => setDefsOpen(true)}
            className="text-[12.5px] text-text-secondary transition-colors hover:text-text-primary"
          >
            Definitions
          </button>
          <ExportButton
            rows={allRows as unknown as Record<string, unknown>[]}
            filename={`creative-testing-${fromDate}-to-${toDate}`}
          />
      </SectionHeader>

      {/* ── filters ───────────────────────────────────────────── */}
      {/* One rule of labelled cells, not a bordered tray of controls.
          Media left this row for the Kind switch on the verdict rule,
          where it reads as what it is: which kind of creative the cards
          below are. */}
      <FilterRule
        // The rule builder is an advanced filter, so it lives behind the
        // disclosure the rest of the surface uses for those -- with its
        // active rule count on the toggle, so a set filter can never be
        // invisible.
        extraCount={multiFilter?.rules.length ?? 0}
        extra={
          <div className="w-full min-w-0">
            <MultiFilter applied={multiFilter} onApply={setMultiFilter} fields={ASSET_FILTER_FIELDS} />
          </div>
        }
        actions={
          <>
            {loading && (
              <span
                className="inline-flex items-center gap-1.5 text-[11.5px] text-text-tertiary"
                role="status"
                aria-live="polite"
              >
                <span
                  className="inline-block h-3 w-3 animate-spin rounded-full border-2 border-current border-t-transparent"
                  aria-hidden="true"
                />
                Loading {fromDate} → {toDate}…
              </span>
            )}
            <span className="text-[11.5px] text-text-tertiary tabular-nums">
              {allRows.length.toLocaleString("en-IN")} asset{allRows.length === 1 ? "" : "s"}
            </span>
          </>
        }
      >
        {/* The same dual-month picker Ads Analyse uses, rather than a
            preset dropdown beside two bare date inputs. It carries its
            own presets and applies from/to in one commit, so changing a
            range is one fetch instead of one per input. */}
        <FilterCell label="Date range">
          <DateRangePicker
            value={{ from: fromDate, to: toDate }}
            preset={preset}
            // Opens leftwards: this trigger sits at the left edge of the
            // filter bar and the panel is ~500px wide, so hanging it off
            // the right edge put the first month off-screen.
            bare
            align="left"
            // The section's own gold, not the app token -- which is named
            // accentYellow but is #1D4E89, a blue nothing else here uses.
            accent={{ solid: CT.goldFill, soft: theme.warningBg }}
            onApply={(r, pk) => {
              setFromDate(r.from);
              setToDate(r.to);
              setPreset(pk);
              // The old preset dropdown did this; a new range is a new
              // result set, so staying on page 5 shows page 5 of
              // something else.
              setPage(0);
            }}
          />
        </FilterCell>

        <FilterCell label="Asset id" className="w-48" htmlFor="ct-asset-search">
          <input
            id="ct-asset-search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search…"
            className={filterControlClass}
          />
        </FilterCell>
      </FilterRule>

      {/* ── which set of assets ───────────────────────────────── */}
      {/* Four tiles and a second labelled row became one rule of pills.
          They were always a single choice — which population the cards
          below are drawn from — and printing each count at 18px made
          four of them compete with the verdicts underneath, which are
          the numbers this section is actually about. The definitions
          they carried are unchanged: every pill keeps its InfoDot. */}
      <div className="flex flex-wrap items-center gap-2 border-b border-border-primary pb-2.5">
        <FieldLabel className="!inline mr-1">Set</FieldLabel>
        {(
          [
            ["all", "All tested", newCount + histCount + refreshCount],
            ["new", "New creatives", newCount],
            ["historical_discarded", "Historical Discarded", histCount],
            // Labelled "Retested", not "Refresh Discarded". These
            // creatives were NOT discarded -- they cleared the
            // impression floor, which is what makes their numbers
            // worth reading in the first place. The key stays
            // refresh_discarded because the API filters on it.
            ["refresh_discarded", "Retested", refreshCount],
          ] as [KindTab, string, number][]
        ).map(([key, label, count]) => {
          const active = kindTab === key;
          return (
            <button
              key={key}
              aria-pressed={active}
              onClick={() => setKindTab(key)}
              className={
                "flex items-center gap-1.5 border px-2 py-1 text-[12.5px] transition-colors " +
                (active
                  ? "border-text-primary bg-bg-surface text-text-primary"
                  : "border-border-primary text-text-secondary hover:bg-bg-surface")
              }
            >
              <span>{label}</span>
              <span className="font-medium tabular-nums text-text-primary">
                {count.toLocaleString("en-IN")}
              </span>
              <InfoDot id={key} />
            </button>
          );
        })}

        {/* NOT a tab. The two beside it filter the table below; this
            counts assets that have no ad at all, so there is nothing for
            the table to show and nothing to click. A plain card, so it
            reads as a number rather than a control.

            Same rule the Untested Assets tab uses -- a link exists, and
            ad_asset_map holds no row for the asset. A second definition
            here would sooner or later disagree with that tab.

            Windowed on the date the asset was MADE, which is the only
            date an untested asset has. "New creatives" beside it windows
            on first_original_ad_date, the day a creative first went
            live. So the two split this window's output on whether it
            reached the air: 555 did, these did not. The backlog line
            underneath is every untested asset regardless of age, which
            is much larger and is the queue the team works through. */}
        <div
          className="flex items-center gap-1.5 border border-dashed border-border-primary px-2 py-1 text-[12.5px] text-text-secondary"
          title={
            `${(unmatched.video ?? 0).toLocaleString("en-IN")} video,` +
            ` ${(unmatched.graphic ?? 0).toLocaleString("en-IN")} graphic,` +
            ` ${(unmatched.influencer ?? 0).toLocaleString("en-IN")} influencer` +
            ` · ${unmatchedBacklog.toLocaleString("en-IN")} in backlog`
          }
        >
          {/* An InfoDot, like the two tiles beside it. This had a `title`
              only, so the definition appeared on hover and nowhere else
              -- unreachable by keyboard, invisible on touch, and gone the
              moment the pointer moved. */}
          <span>Not matched</span>
          <span className="font-medium tabular-nums text-text-primary">
            {unmatchedInWindow.toLocaleString("en-IN")}
          </span>
          <span className="text-text-tertiary tabular-nums">
            + {unmatchedBacklog.toLocaleString("en-IN")} backlog
          </span>
          <InfoDot id="not_matched" />
        </div>

        <span className="ml-auto max-w-[26rem] text-[11px] text-text-tertiary">
          Historical Discarded and Retested split on <b>lifetime</b> impressions — the{" "}
          {IMPRESSION_FLOOR.toLocaleString("en-IN")} floor, across every ad that ever carried
          the asset, not the selected dates.
        </span>
      </div>

      <SpendSplit rows={allRows} metaSpend={metaSpend} matchedSpend={matchedSpend} from={fromDate} to={toDate} />

      {/* ── verdict buckets ───────────────────────────────────── */}
      {/* Cards, not chips. An earlier pass made these a chip row with the
          spend behind a tooltip, on the argument that a verdict is a
          label rather than a quantity. That was wrong for this section:
          the spend BEHIND each verdict is the decision — how much money
          is sitting in Discarded, how little is behind the Winners — and
          a figure you have to hover to read is a figure nobody reads.

          Each card keeps its accent as a rule along the top, which is
          the one place this surface still spends colour on a category,
          because the seven verdicts are the section's own vocabulary. */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <FieldLabel>Verdict · click a card to filter</FieldLabel>
        <div className="flex items-center gap-1.5">
          <FieldLabel className="!inline">Kind</FieldLabel>
          <Segmented
            options={[
              { value: "", label: "All", title: "Every medium" },
              { value: "video", label: "Video" },
              { value: "graphic", label: "Graphic" },
              { value: "influencer", label: "Influencer" },
            ]}
            value={media}
            onChange={(v) => setMedia(v as "" | MediaKey)}
          />
        </div>
      </div>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-7">
        {CATEGORY_ORDER.map((c) => {
          const n = categoryCounts[c] ?? 0;
          const active = category === c;
          return (
            <button
              key={c}
              onClick={() => setCategory(active ? "" : c)}
              aria-pressed={active}
              title={`${c} · ${n.toLocaleString("en-IN")} assets · spend ${fmtMoney(derived.spendByCat[c] ?? 0)}${active ? " · click to clear" : " · click to filter"}`}
              className={
                "overflow-hidden border text-left transition-colors " +
                (active
                  ? "border-text-primary bg-bg-surface"
                  : "border-border-primary bg-bg-white hover:bg-bg-surface")
              }
            >
              <div style={{ height: 3, backgroundColor: CAT_ACCENT[c] }} />
              <div className="px-3 py-2.5">
                <div className="text-[10px] font-semibold uppercase tracking-[0.07em] text-text-tertiary">
                  {c}
                </div>
                <div className="mt-1 text-[24px] font-medium leading-none tabular-nums text-text-primary">
                  {n.toLocaleString("en-IN")}
                </div>
                <div className="mt-1.5 text-[11px] text-text-tertiary">
                  Spend{" "}
                  <span className="tabular-nums" style={{ color: CAT_ACCENT[c] }}>
                    {fmtMoney(derived.spendByCat[c] ?? 0)}
                  </span>
                </div>
              </div>
            </button>
          );
        })}
      </div>

      {/* Everything below is derived from the fetch, so while one is in
          flight it is the PREVIOUS window's numbers. Dimming says that
          without blanking figures the eye may still want to compare. */}
      <div
        className={loading ? "pointer-events-none opacity-40 transition-opacity" : "transition-opacity"}
      >

      {/* ── Overview — Performance ────────────────────────────── */}
      {totals && (
        <div
          className="overflow-hidden rounded-lg border bg-white shadow-sm"
          style={{ borderColor: CT.border }}
        >
          <div
            className="flex flex-wrap items-center justify-between gap-2 border-b px-4 py-2.5"
            style={{ borderColor: CT.border }}
          >
            <div className="text-sm font-semibold tracking-wide" style={{ color: CT.ink }}>
              OVERVIEW <span style={{ color: CT.muted }}>—</span> PERFORMANCE
            </div>
            <div
              className="rounded-md border px-2 py-1 text-[10px] font-semibold uppercase tracking-wider"
              style={{ borderColor: CT.gold, color: CT.goldDeep, backgroundColor: theme.accentYellowBg }}
            >
              sum &amp; avg · {fromDate} → {toDate} ·{" "}
              {totals.assets.toLocaleString("en-IN")} assets
            </div>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4">
            {(
              [
                ["TOTAL AMOUNT SPENT", fmtMoney(totals.spend), "Sum · INR · inside the selected dates", false],
                ["TOTAL IMPRESSIONS", Math.round(totals.impressions).toLocaleString("en-IN"), "Sum · inside the selected dates", false],
                ["AVG. HOOK RATE", pct(totals.three_sec_plays, imp), "Sum(3-Sec Video Plays) ÷ Sum(Impressions) · inside the selected dates", false],
                ["AVG. OUTBOUND CTR", pct(totals.outbound_clicks, imp), "Sum(Outbound Clicks) ÷ Sum(Impressions) · inside the selected dates", false],
                ["AVG. ENGAGEMENT RATE", pct(totals.post_engagements, imp), "Sum(Post Engagements) ÷ Sum(Impressions) · inside the selected dates", false],
                ["AVG. THRUPLAY RATE", pct(totals.thruplays, imp), "Sum(ThruPlays) ÷ Sum(Impressions) · inside the selected dates", false],
                ["AVG. HOLD RATE", pct(totals.thruplays, totals.three_sec_plays), "Sum(ThruPlays) ÷ Sum(3-Sec Video Plays) · inside the selected dates", false],
                ["CT ROAS", fmtNum(totals.roas), "Sum(Conv. Value) ÷ Sum(Spend)", true],
              ] as [string, string, string, boolean][]
            ).map(([label, value, formula, hi]) => (
              <div
                key={label}
                className="border-b border-r p-4 last:border-r-0"
                style={{
                  borderColor: CT.border,
                  backgroundColor: hi ? CT.goldFill : theme.bgWhite,
                }}
              >
                <div
                  className="text-[10px] font-semibold uppercase tracking-wider"
                  style={{ color: hi ? "#F4EBD8" : CT.muted }}
                >
                  {label}
                </div>
                <div
                  className="mt-1 text-2xl font-bold tracking-tight"
                  style={{ color: hi ? theme.bgWhite : CT.ink }}
                >
                  {value}
                </div>
                <div className="mt-1 text-[10px]" style={{ color: hi ? theme.bgBase : CT.goldDeep }}>
                  {formula}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* ── funnel + focus strips ─────────────────────────────── */}
      <div className="grid gap-3 lg:grid-cols-3">
        <div
          className="rounded-lg border bg-white p-3 shadow-sm lg:col-span-2"
          style={{ borderColor: CT.border }}
        >
          <div className="mb-2 flex items-baseline justify-between">
            <div className="text-sm font-semibold" style={{ color: CT.ink }}>
              CREATIVE TYPE FUNNEL{" "}
              <span className="text-[11px] font-normal" style={{ color: CT.muted }}>
                distribution across categories
              </span>
            </div>
            <div className="text-[11px]" style={{ color: CT.muted }}>
              {allRows.length} assets
            </div>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full min-w-[720px] border-collapse text-xs">
              <thead>
                <tr>
                  <th className="px-2 py-1" />
                  <th className="px-2 py-1" />
                  {FUNNEL_GROUPS.map((g) => (
                    <th
                      key={g.label}
                      colSpan={g.cats.length}
                      className="px-2 py-1.5 text-center text-[10px] font-semibold uppercase tracking-wider"
                      style={{ backgroundColor: g.tint, color: CAT_ACCENT[g.cats[0]] }}
                    >
                      {g.label}
                    </th>
                  ))}
                </tr>
                <tr style={{ color: CT.muted }}>
                  <th className="px-2 py-1.5 text-left text-[10px] uppercase tracking-wider">
                    Creative type
                  </th>
                  <th className="px-2 py-1.5 text-right text-[10px] uppercase tracking-wider">
                    Total
                  </th>
                  {FUNNEL_GROUPS.flatMap((g) =>
                    g.cats.map((c) => (
                      <th
                        key={c}
                        className="px-2 py-1.5 text-right text-[10px] uppercase tracking-wider"
                        style={{ backgroundColor: g.tint }}
                      >
                        {FUNNEL_SHORT[c]}
                      </th>
                    )),
                  )}
                </tr>
              </thead>
              <tbody>
                {CTYPES.map((ct) => {
                  const row = derived.funnel[ct];
                  const tot = CATEGORY_ORDER.reduce((a, c) => a + row[c], 0);
                  if (!tot) return null;
                  return (
                    <tr key={ct} className="border-t" style={{ borderColor: CT.border }}>
                      <td
                        className="px-2 py-2 font-medium"
                        style={{ color: CREATIVE_FOCUS_COLOR[ct] }}
                      >
                        {ct}
                        <div className="text-[10px] font-normal" style={{ color: CT.muted }}>
                          {tot} assets
                        </div>
                      </td>
                      <td className="px-2 py-2 text-right text-base font-bold">{tot}</td>
                      {FUNNEL_GROUPS.flatMap((g) =>
                        g.cats.map((c) => {
                          const n = row[c];
                          const share = tot ? (n / tot) * 100 : 0;
                          return (
                            <td key={c} className="px-2 py-2 align-top">
                              <div className="flex items-baseline justify-end gap-1">
                                <span className="text-sm font-semibold">{n}</span>
                                <span className="text-[10px]" style={{ color: CT.muted }}>
                                  {share.toFixed(0)}%
                                </span>
                              </div>
                              <div
                                className="mt-1 h-1 w-full rounded"
                                style={{ backgroundColor: "#EFEDE7" }}
                              >
                                <div
                                  className="h-1 rounded"
                                  style={{
                                    width: `${share}%`,
                                    backgroundColor: CAT_ACCENT[c],
                                  }}
                                />
                              </div>
                            </td>
                          );
                        }),
                      )}
                    </tr>
                  );
                })}
                <tr
                  className="border-t-2"
                  style={{ borderColor: CT.border, backgroundColor: CT.cream }}
                >
                  <td className="px-2 py-2 text-[10px] font-semibold uppercase tracking-wider">
                    Grand total
                  </td>
                  <td className="px-2 py-2 text-right text-base font-bold">{allRows.length}</td>
                  {FUNNEL_GROUPS.flatMap((g) =>
                    g.cats.map((c) => {
                      const n = categoryCounts[c] ?? 0;
                      const share = allRows.length ? (n / allRows.length) * 100 : 0;
                      return (
                        <td key={c} className="px-2 py-2 text-right">
                          <span className="text-sm font-bold">{n}</span>{" "}
                          <span className="text-[10px]" style={{ color: CT.muted }}>
                            {share.toFixed(0)}%
                          </span>
                        </td>
                      );
                    }),
                  )}
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <div className="space-y-3">
          <div
            className="rounded-lg border bg-white p-3 shadow-sm"
            style={{ borderColor: CT.border }}
          >
            <div className="mb-2 flex items-baseline justify-between">
              <div className="text-sm font-semibold" style={{ color: CT.ink }}>
                PRODUCT IN FOCUS
              </div>
              <div className="text-[10px]" style={{ color: CT.muted }}>
                landing-page hierarchy from ad name
              </div>
            </div>
            <div className="flex flex-wrap gap-2">
              {PRODUCT_FOCUS_ORDER.map((k) => {
                const n = derived.productFocus[k];
                return (
                  <span
                    key={k}
                    className="inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs"
                    style={{
                      borderColor: CT.border,
                      backgroundColor: n ? theme.bgWhite : CT.cream,
                      color: n ? CT.ink : CT.muted,
                    }}
                  >
                    <span
                      className="inline-block h-2 w-2 rounded-full"
                      style={{ backgroundColor: PRODUCT_FOCUS_COLOR[k] }}
                    />
                    <b>{n}</b> {k} page
                  </span>
                );
              })}
            </div>
          </div>

          <div
            className="rounded-lg border bg-white p-3 shadow-sm"
            style={{ borderColor: CT.border }}
          >
            <div className="mb-2 flex items-baseline justify-between">
              <div className="text-sm font-semibold" style={{ color: CT.ink }}>
                CREATIVE FOCUS
              </div>
              <div className="text-[10px]" style={{ color: CT.muted }}>
                IFAD · GAD · VID
              </div>
            </div>
            <div className="flex flex-wrap gap-2">
              {CTYPES.map((k) => {
                const n = derived.creativeFocus[k] ?? 0;
                if (!n) return null;
                return (
                  <span
                    key={k}
                    className="inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs"
                    style={{ borderColor: CT.border, color: CT.ink }}
                  >
                    <span
                      className="inline-block h-2 w-2 rounded-full"
                      style={{ backgroundColor: CREATIVE_FOCUS_COLOR[k] }}
                    />
                    <b>{n}</b> {k}
                  </span>
                );
              })}
            </div>
          </div>
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-border-primary bg-error-bg p-3 text-sm text-error-text">
          {error}
        </div>
      )}

      </div>{/* end dim-while-loading */}

      {openAsset && (
        <AssetAdsModal assetId={openAsset} onClose={() => setOpenAsset(null)} />
      )}

      {/* ── category definitions ─────────────────────── */}
      {defsOpen && (
        <div
          className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/40 p-4 sm:p-8"
          onClick={() => setDefsOpen(false)}
        >
          <div
            className="w-full max-w-5xl rounded-xl bg-white shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            {/* header */}
            <div
              className="flex items-start justify-between border-b px-6 py-4"
              style={{ borderColor: CT.border }}
            >
              <div>
                <h3 className="text-lg font-bold" style={{ color: CT.ink }}>
                  Category Definitions — 3-Filter Logic
                </h3>
                <p className="mt-0.5 text-sm" style={{ color: CT.muted }}>
                  F1 Impressions · F2 (ROAS <b>or</b> Cost/NCP) · F3 Cost/FTEWV
                </p>
              </div>
              <button
                onClick={() => setDefsOpen(false)}
                aria-label="Close"
                className="text-2xl leading-none"
                style={{ color: CT.muted }}
              >
                ✕
              </button>
            </div>

            <div className="px-6 pb-6">
              <SectionRule label="Evaluation thresholds" />

              <div className="grid gap-3 md:grid-cols-3">
                <div className="rounded-lg border p-4" style={{ backgroundColor: CT.cream, borderColor: CT.border }}>
                  <div className="text-[11px] font-semibold uppercase tracking-wider" style={{ color: CT.ink }}>
                    F1 — Min impressions
                  </div>
                  <div className="mt-1 text-3xl font-bold" style={{ color: CT.ink }}>50,000</div>
                  <p className="mt-1 text-xs leading-relaxed" style={{ color: CT.muted }}>
                    Must pass before evaluation is considered valid.
                  </p>
                </div>

                <div className="rounded-lg border p-4" style={{ backgroundColor: CT.cream, borderColor: CT.border }}>
                  <div className="flex items-center gap-2 text-[11px] font-semibold uppercase tracking-wider" style={{ color: CT.ink }}>
                    F2 — ROAS
                    <span
                      className="rounded px-1.5 py-0.5 text-[10px] font-bold"
                      style={{ backgroundColor: theme.warningBg, color: CT.goldDeep }}
                    >
                      OR
                    </span>
                    Cost/NCP
                  </div>
                  <div className="mt-1 flex items-end gap-6">
                    <div>
                      <div className="text-[10px] uppercase tracking-wide" style={{ color: CT.muted }}>ROAS</div>
                      <div className="text-2xl font-bold" style={{ color: CT.ink }}>&ge; 3&times;</div>
                    </div>
                    <div>
                      <div className="text-[10px] uppercase tracking-wide" style={{ color: CT.muted }}>Cost/NCP</div>
                      <div className="text-2xl font-bold" style={{ color: CT.ink }}>&le; &#8377;525</div>
                    </div>
                  </div>
                  <p className="mt-1 text-xs leading-relaxed" style={{ color: CT.muted }}>
                    Passes when <b>either</b> ROAS or Cost/NCP clears its bar.
                  </p>
                </div>

                <div className="rounded-lg border p-4" style={{ backgroundColor: CT.cream, borderColor: CT.border }}>
                  <div className="text-[11px] font-semibold uppercase tracking-wider" style={{ color: CT.ink }}>
                    F3 — Cost / FTEWV
                  </div>
                  <div className="mt-1 text-3xl font-bold" style={{ color: CT.ink }}>&le; &#8377;12</div>
                  <p className="mt-1 text-xs leading-relaxed" style={{ color: CT.muted }}>
                    First-time engaged-view-purchase cost.
                  </p>
                </div>
              </div>

              <SectionRule label="Categorisation matrix" />

              <p className="text-sm leading-relaxed" style={{ color: CT.ink }}>
                Each ad is evaluated against the three filters. A <b>✓</b> means the filter must
                pass for that category; a <b>—</b> means it isn&rsquo;t checked; a <b>~</b> means
                either state is fine. Categories are matched top-down — the first matching row
                wins, which is why a &ldquo;—&rdquo; can mean &ldquo;already ruled out above&rdquo;.
              </p>

              <div className="mt-3">
                <Callout icon="◆">
                  <b style={{ color: CT.goldDeep }}>F3 (Cost/FTEWV) is a universal quality metric</b>{" "}
                  — it is evaluated for every ad and acts as the upgrade gate across categories
                  (F1-only &rarr; P1; F1+F3 &rarr; P0; F1+F2 &rarr; Winner; F1+F2+F3 &rarr;
                  Incremental Winner). P2 stays P2 whether F3 passes or not — ROAS clearing with
                  no F1 is the deciding signal.
                </Callout>
                <Callout icon="⌛">
                  <b style={{ color: CT.goldDeep }}>14-day evaluation buffer</b> — ads within
                  their first 14 days of <code>ad_created</code> that hit no filter drop into{" "}
                  <b style={{ color: CT.goldDeep }}>Result Awaited</b> instead of Discarded. Once an
                  ad crosses day 14 without lighting any filter, it falls through to Discarded.
                  Categories that DO match a filter (Winner / P0 / P1 / P2) are unaffected.
                </Callout>
              </div>

              <div className="mt-3 overflow-x-auto">
                <table className="w-full text-left text-sm">
                  <thead>
                    <tr style={{ backgroundColor: CT.cream }}>
                      <th className="px-3 py-2 text-[11px] font-semibold uppercase tracking-wider" style={{ color: CT.muted }}>
                        Category
                      </th>
                      <th className="px-2 py-2 text-center text-[11px] font-semibold" style={{ color: CT.muted }}>F1</th>
                      <th className="px-2 py-2 text-center text-[11px] font-semibold leading-tight" style={{ color: CT.muted }}>
                        F2<br /><span className="text-[9px] font-normal">(ROAS or Cost/NCP)</span>
                      </th>
                      <th className="px-2 py-2 text-center text-[11px] font-semibold leading-tight" style={{ color: CT.muted }}>
                        F3<br /><span className="text-[9px] font-normal">(Cost/FTEWV)</span>
                      </th>
                      <th className="px-3 py-2 text-[11px] font-semibold uppercase tracking-wider" style={{ color: CT.muted }}>
                        Action
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {CAT_MATRIX.map((r) => (
                      <tr key={r.cat} className="border-t" style={{ borderColor: CT.border }}>
                        <td className="px-3 py-2.5">
                          <span
                            className="inline-block whitespace-nowrap rounded-full border px-2.5 py-1 text-[11px] font-semibold uppercase tracking-wide"
                            style={{
                              color: CAT_ACCENT[r.cat],
                              borderColor: CAT_ACCENT[r.cat] + "55",
                              backgroundColor: CAT_ACCENT[r.cat] + "10",
                            }}
                          >
                            {r.cat}
                          </span>
                        </td>
                        <td className="px-2 py-2.5"><MarkCell mark={r.f1} /></td>
                        <td className="px-2 py-2.5"><MarkCell mark={r.f2} note={r.f2Note} /></td>
                        <td className="px-2 py-2.5"><MarkCell mark={r.f3} /></td>
                        <td className="px-3 py-2.5" style={{ color: CT.ink }}>{r.action}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <p className="mt-2 text-xs leading-relaxed" style={{ color: CT.muted }}>
                <b>P2 differs from the legacy dashboard.</b> Here P2 is reached on <b>ROAS alone</b>
                — Cost/NCP clearing does not qualify an asset for P2, because the backend&rsquo;s
                P2 branch tests ROAS only, not the full F2 OR. Every other row matches.
              </p>

              <SectionRule label="Asset-level rules" />

              <div className="grid gap-4 text-sm md:grid-cols-2">
                <div>
                  <div className="font-semibold" style={{ color: CT.ink }}>New creative vs Iteration</div>
                  <p className="mt-1 leading-relaxed" style={{ color: CT.muted }}>
                    Decided by the asset&rsquo;s own creation date in its register, never by an ad
                    date. Created inside the window &rarr; <b>New</b>. Created earlier, only ever run
                    as a duplicated (&ldquo;copy&rdquo;) ad, or with no creation date on record
                    &rarr; <b>Iteration</b>. 46% of mapped ads carry &ldquo;copy&rdquo; in the name,
                    so dating off ads would make every duplicated creative look newly tested.
                  </p>
                </div>
                <div>
                  <div className="font-semibold" style={{ color: CT.ink }}>One verdict per asset</div>
                  <p className="mt-1 leading-relaxed" style={{ color: CT.muted }}>
                    The matrix above categorises an <b>ad</b>. An asset takes the <b>best</b> verdict
                    any of its ads reached — a creative that produced one Winner is a Winner,
                    even if another ad using it was discarded. The creative proved itself at least
                    once, and that is what the section is asking.
                  </p>
                </div>
              </div>
            </div>
          </div>
        </div>
      )}


      {/* ── the assets ────────────────────────────────────────── */}
      {/* The point of the section, so it comes before the analysis
          rather than after four screens of it. Grid or table is the
          switch on the title; both read the same page of the same
          rows. */}
      {view === "grid" ? (
        loading ? (
          <div className="grid grid-cols-2 gap-4 md:grid-cols-3 xl:grid-cols-4">
            {Array.from({ length: 8 }).map((_, i) => (
              <div
                key={`ck-${i}`}
                className="border border-border-primary bg-bg-white"
                style={{ opacity: 1 - i * 0.07 }}
              >
                <div className="aspect-[4/3] w-full animate-pulse bg-bg-muted" />
                <div className="flex flex-col gap-2 p-3">
                  <div className="h-3 w-2/3 animate-pulse bg-bg-muted" />
                  <div className="h-8 w-full animate-pulse bg-bg-muted" />
                </div>
              </div>
            ))}
          </div>
        ) : pageRows.length === 0 ? (
          <p className="border-b border-border-primary py-8 text-center text-[13px] text-text-tertiary">
            No assets tested in this window.
          </p>
        ) : (
          <div className="grid grid-cols-2 gap-4 md:grid-cols-3 xl:grid-cols-4">
            {pageRows.map((r) => (
              <AssetCard key={r.asset_id} r={r} onOpen={() => setOpenAsset(r.asset_id)} />
            ))}
          </div>
        )
      ) : (
        tableBlock
      )}

      <div className="flex items-center justify-between border-b border-border-primary pb-2.5 text-[11.5px] text-text-tertiary">
        <span>
          {view === "grid" ? "Click Preview to view the asset or View ads for its results" : "Click a row to see its ads"} ·{" "}
          {allRows.length.toLocaleString("en-IN")} asset{allRows.length === 1 ? "" : "s"} · showing{" "}
          {pageRows.length ? page * PAGE_SIZE + 1 : 0}–{page * PAGE_SIZE + pageRows.length}
        </span>
        <div className="flex gap-3">
          <button
            disabled={page === 0}
            onClick={() => setPage((p) => Math.max(0, p - 1))}
            className="text-text-secondary transition-colors hover:text-text-primary disabled:opacity-40"
          >
            Prev
          </button>
          <button
            disabled={(page + 1) * PAGE_SIZE >= allRows.length}
            onClick={() => setPage((p) => p + 1)}
            className="text-text-secondary transition-colors hover:text-text-primary disabled:opacity-40"
          >
            Next
          </button>
        </div>
      </div>

    </div>
  );
}

export default CreativeTesting;
