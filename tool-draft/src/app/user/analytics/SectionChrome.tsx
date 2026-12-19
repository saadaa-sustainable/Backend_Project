"use client";

/**
 * The four bands every analytics section is built from.
 *
 * One file, because the sections drifted: Ads Analyse used custom card
 * selects, Last Click UTM used native <select>s, CPIS used a third
 * shape, and each grew its own KPI treatment. Three control styles on
 * one surface is three things to learn.
 *
 * The grammar is the surface brief's, not mine:
 *
 *   "Rules, never boxes: hairlines separate rows and sections, and
 *    nothing on the surface carries both a border and a shadow."
 *   "Filters sit on one rule above the table as labelled cells, not
 *    floating selects."
 *   "the verdict band -- SCALE / PAUSE / MONITOR as flat colour fields
 *    carrying counts, spanning the content width, not cards."
 *   "Isotype's own label register: small caps, tracked out, above every
 *    column and field."
 *
 * So: no card wrappers, no rounded tiles, no shadows. A section is a
 * title on a rule, a filter rule, a figure band, and the table.
 */

import { useState } from "react";
import { RiArrowDownSLine } from "@remixicon/react";
import { Button } from "@/components/base/buttons/button";
import { SegmentedControl, SegmentedControlItem } from "@/components/base/segmented-control/segmented-control";
import { Frame, FrameFooter, FramePanel } from "@/components/reui/frame";
import { MarkHelp } from "./Pictograms";

/* ── labels ──────────────────────────────────────────────────────── */

/** The label register: small caps, tracked out, above the thing. */
export function FieldLabel({ children, className = "" }: { children: React.ReactNode; className?: string }) {
  return <span className={`block text-body-2-medium text-text-secondary ${className}`}>{children}</span>;
}


export function SectionHeader({
  title,
  helpId,
  children,
}: {
  title: string;
  /** Article in the Help section this title's `?` opens. */
  helpId?: string;
  /** Controls that belong to the title rather than the filters -- a
   *  level toggle, a view switch. Right-aligned. */
  children?: React.ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div className="flex items-center gap-2">
        <h2 className="m-0 text-title-2-medium text-text-primary">{title}</h2>
        {helpId && (
          <a
            href={`#help`}
            aria-label={`Help for ${title}`}
            title={`Help for ${title}`}
            className="inline-flex text-text-tertiary transition-colors hover:text-text-primary"
          >
            <MarkHelp />
          </a>
        )}
      </div>
      {children && <div className="flex flex-wrap items-center gap-2">{children}</div>}
    </div>
  );
}

/**
 * A choice between two or three views of the same data.
 *
 * Distinct from a filter: a segmented control never refetches and never
 * narrows the rows -- it swaps which cells of the response are shown
 * (Ads-that-name-it against Its-share-of-spend, Equal against
 * Value-weighted, Ads against Ad Sets). Filters narrow; these reframe.
 * Keeping them out of the filter rule is what makes the rule's own
 * count of set filters honest.
 */
/** BoardUI's segmented control behind the same three props. */
export function Segmented({
  options,
  value,
  onChange,
}: {
  options: { value: string; label: string; title?: string }[];
  value: string;
  onChange: (v: string) => void;
}) {
  return (
    <SegmentedControl aria-label="View" selectedKeys={new Set([value])}
                      onSelectionChange={(keys) => { const k = [...keys][0]; if (k !== undefined) onChange(String(k)); }}>
      {options.map((o) => (
        // title is not in React Aria's props but reaches the button, and the hints are worth keeping.
        <SegmentedControlItem key={o.value} id={o.value} {...({ title: o.title } as object)}>{o.label}</SegmentedControlItem>
      ))}
    </SegmentedControl>
  );
}


export function FilterRule({
  children,
  extra,
  extraCount = 0,
  actions,
}: {
  /** Always-visible cells. Keep to four or five; the rest go in `extra`. */
  children: React.ReactNode;
  /** Cells revealed by "More filters". */
  extra?: React.ReactNode;
  /** How many of the hidden filters are currently set, shown on the toggle. */
  extraCount?: number;
  /** Export, column picker, inspector -- right-aligned, never wrapping
   *  into the filter cells. */
  actions?: React.ReactNode;
}) {
  const [open, setOpen] = useState(false);
  /* The approved design draws this as one bordered bar of rounded pill
     controls, not as underlined cells on a hairline. An earlier pass
     followed the surface brief's "rules, never boxes" and produced the
     underlined version; the design the user signed off is the bar, and
     it wins. The bar carries a border and NO shadow, so the one rule
     the brief is unambiguous about still holds. */
  return (
    <Frame spacing="xs">
      <FramePanel className="flex flex-wrap items-center gap-2">
        {children}
        {extra && (
          <Button variant="secondary" size="small" trailingIcon={RiArrowDownSLine} aria-expanded={open} onClick={() => setOpen((v) => !v)}>
            More filters{extraCount > 0 ? ` · ${extraCount}` : ""}
          </Button>
        )}
        {actions && <div className="ml-auto flex flex-wrap items-center gap-2">{actions}</div>}
      </FramePanel>
      {extra && open && <FramePanel className="flex flex-wrap items-center gap-2">{extra}</FramePanel>}
    </Frame>
  );
}

export function FilterCell({
  label,
  children,
  className = "",
  htmlFor,
}: {
  label: string;
  children: React.ReactNode;
  className?: string;
  htmlFor?: string;
}) {
  /* A pill, with its label inline and quiet in front of the control --
     "Media: all", "Account: all accounts". The approved design shows a
     row of these rather than stacked caption-over-field cells, which is
     what makes the bar read as one line of choices.

     Still a DIV, not a LABEL: a label forwards its clicks to the control
     it labels, which broke the date picker's trigger and made the
     account select unreachable. The filter harness caught it. */
  return (
    <div
      className={`flex h-8 min-w-0 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border border-border-button-default bg-background-primary-default px-2.5 hover:border-border-button-hover ${className}`}
    >
      <label htmlFor={htmlFor} className="shrink-0 text-body-2-medium text-text-tertiary">
        {label}
      </label>
      {children}
    </div>
  );
}

/** The control inside a filter pill. The pill carries the border, so the
 *  control itself is bare -- otherwise every filter reads as a box
 *  inside a box. */
export const filterControlClass =
  "min-w-0 border-0 bg-transparent p-0 text-[13px] font-medium text-text-primary " +
  "outline-none placeholder:font-normal placeholder:text-text-tertiary " +
  "focus:outline-none";

/* ── band 3: figures, no boxes ───────────────────────────────────── */

export interface Figure {
  label: string;
  /** Pre-formatted. The caller owns units, because only it knows them. */
  value: React.ReactNode;
  /** One line under the figure: its basis, its period, its caveat. */
  basis?: React.ReactNode;
  /** The definition, on hover. Keeps a sentence off the screen without
   *  losing it -- the same bargain the `?` makes with Help. */
  title?: string;
}

/**
 * `compact` is for a band that is subordinate to another band on the
 * same screen -- the name-miss worklist under the cascade, say. Same
 * grammar, one step down in the hierarchy, so the panel's figures do
 * not shout over the section's own.
 */
/** Literal class names, not `lg:grid-cols-${n}`.
 *
 *  Tailwind scans source statically and only emits classes it can see
 *  written out, so an interpolated name produces no CSS at all and the
 *  grid silently keeps its mobile column count. Spelling them out is
 *  what makes the class exist. */
const FIGURE_COLUMNS: Record<number, string> = {
  1: "lg:grid-cols-1",
  2: "lg:grid-cols-2",
  3: "lg:grid-cols-3",
  4: "lg:grid-cols-4",
  5: "lg:grid-cols-5",
  6: "lg:grid-cols-6",
};

/** The headline figures, as BoardUI's stat row: one bordered card, a cell per figure. */
export function FigureBand({
  figures,
  className = "",
  compact = false,
}: {
  figures: Figure[];
  className?: string;
  compact?: boolean;
  singleRow?: boolean;
}) {
  return (
    <div className={`grid w-full grid-cols-2 overflow-hidden rounded-2xl border border-border-table sm:grid-cols-3 ${
      FIGURE_COLUMNS[figures.length] ?? "lg:grid-cols-4"} ${className}`}>
      {figures.map((f) => (
        <section key={f.label} title={f.title}
                 className={`-mb-px -me-px flex min-w-0 flex-col gap-0.5 border-b border-e border-separator-border ${compact ? "p-3" : "p-4"}`}>
          <FieldLabel className="truncate">{f.label}</FieldLabel>
          <div className={`whitespace-nowrap text-text-primary tabular-nums ${compact ? "text-headline-medium" : "text-title-2-medium"}`}>{f.value}</div>
          {f.basis && <div className="text-body-2-medium text-text-tertiary tabular-nums">{f.basis}</div>}
        </section>
      ))}
    </div>
  );
}


export interface Verdict {
  key: string;
  label: string;
  count: number;
  /** Second line -- spend behind the verdict, usually. */
  under?: React.ReactNode;
  tone: "scale" | "pause" | "monitor" | "report";
  selected?: boolean;
  onSelect?: () => void;
}

const TONE: Record<Verdict["tone"], string> = {
  // Flat colour fields. Signal red is reserved by law for a fired rule,
  // which is exactly what PAUSE is.
  scale: "bg-success-bg text-success-text",
  pause: "bg-error-bg text-error-text",
  monitor: "bg-warning-bg text-warning-text",
  report: "bg-bg-muted text-text-secondary",
};

export function VerdictBand({ verdicts }: { verdicts: Verdict[] }) {
  const total = verdicts.reduce((n, v) => n + v.count, 0) || 1;
  return (
    <div className="flex w-full flex-wrap overflow-hidden rounded-2xl border border-border-table">
      {verdicts.map((v) => {
        const body = (
          <>
            <FieldLabel className="!text-current opacity-80">{v.label}</FieldLabel>
            <div className="mt-1 text-[24px] font-medium leading-none tabular-nums">
              {v.count.toLocaleString("en-IN")}
            </div>
            {v.under && <div className="mt-1 text-[11.5px] opacity-80 tabular-nums">{v.under}</div>}
          </>
        );
        // Width carries the count: one mark, one unit. A verdict holding
        // four fifths of the ads occupies four fifths of the band.
        const grow = Math.max(v.count / total, 0.08);
        const cls = `flex min-w-[140px] flex-col px-4 py-3 text-left transition-opacity ${TONE[v.tone]} ${
          v.selected ? "" : v.onSelect ? "opacity-90 hover:opacity-100" : ""
        } ${v.selected ? "ring-1 ring-inset ring-text-primary" : ""}`;
        return v.onSelect ? (
          <button
            key={v.key}
            type="button"
            onClick={v.onSelect}
            aria-pressed={v.selected}
            className={cls}
            style={{ flexGrow: grow, flexBasis: 0 }}
          >
            {body}
          </button>
        ) : (
          <div key={v.key} className={cls} style={{ flexGrow: grow, flexBasis: 0 }}>
            {body}
          </div>
        );
      })}
    </div>
  );
}

/* ── ranked list: what the colour-topped tiles become ────────────── */

export interface RankedRow {
  key: string;
  label: React.ReactNode;
  value: React.ReactNode;
  /** 0..1. Drives the bar and, with `share`, the right-hand percentage. */
  fraction: number;
  share?: React.ReactNode;
  onSelect?: () => void;
  selected?: boolean;
}

/**
 * A ranked list with a bar, replacing a grid of tiles.
 *
 * Ten channels as ten colour-topped cards spent a whole screen and gave
 * the hue of each card a meaning it did not have. Rank answers "which",
 * the bar answers "by how much", and one monochrome ramp means the
 * colour is not pretending to be a category.
 */
export function RankedList({ rows, labelWidth = 150 }: { rows: RankedRow[]; labelWidth?: number }) {
  return (
    <div className="flex flex-col">
      {rows.map((r, i) => {
        const inner = (
          <>
            <div className="shrink-0 truncate text-[13px] text-text-primary" style={{ width: labelWidth }}>
              {r.label}
            </div>
            <div className="h-1.5 min-w-[40px] flex-1 overflow-hidden rounded-full bg-bg-muted">
              <div
                className="h-full rounded-full bg-text-primary"
                style={{ width: `${Math.max(Math.min(r.fraction, 1), 0) * 100}%`, opacity: 1 - Math.min(i, 5) * 0.13 }}
              />
            </div>
            <div className="w-[96px] shrink-0 text-right text-[13px] text-text-primary tabular-nums">{r.value}</div>
            {r.share !== undefined && (
              <div className="w-[52px] shrink-0 text-right text-[12px] text-text-tertiary tabular-nums">{r.share}</div>
            )}
          </>
        );
        const cls = `flex items-center gap-3 border-t border-border-soft py-2 first:border-t-0 ${
          r.onSelect ? "cursor-pointer hover:bg-bg-surface" : ""
        } ${r.selected ? "bg-bg-surface" : ""}`;
        return r.onSelect ? (
          <button key={r.key} type="button" onClick={r.onSelect} aria-pressed={r.selected} className={`${cls} text-left`}>
            {inner}
          </button>
        ) : (
          <div key={r.key} className={cls}>
            {inner}
          </div>
        );
      })}
    </div>
  );
}

/* ── the table's frame ───────────────────────────────────────────── */

/**
 * Full bleed to the content column, hairline rules between rows, no
 * container -- the brief's first viewport, exactly. Horizontal scroll
 * lives here so a 74-column table never widens the page.
 */
/** A table in ReUI's Frame: the table scrolls inside the panel, the footer sits below it. */
export function TableFrame({ children, footer }: { children: React.ReactNode; footer?: React.ReactNode }) {
  return (
    <Frame spacing="xs">
      <FramePanel className="overflow-x-auto p-0">{children}</FramePanel>
      {footer && <FrameFooter className="flex flex-wrap items-center justify-between gap-3">{footer}</FrameFooter>}
    </Frame>
  );
}
