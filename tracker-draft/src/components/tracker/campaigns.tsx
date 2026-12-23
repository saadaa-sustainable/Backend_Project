"use client";

import { useEffect, useState } from "react";
import { parseDate } from "@internationalized/date";
import { RiCloseLine, RiSearchLine } from "@remixicon/react";
import { Chip } from "@/components/base/badges/chip";
import { Button } from "@/components/base/buttons/button";
import { DateRangePicker } from "@/components/base/date-picker/date-range-picker";
import { InputBase } from "@/components/base/input/input";
import { Skeleton } from "@/components/base/skeleton/skeleton";
import { Block, DataTable, type Col } from "@/components/tracker/kit";
import { useAssumptions } from "@/components/tracker/pnl";
import { MetaCampaignResult, findMeta } from "@/components/tracker/meta-campaign";
import { computePnl, type Pnl } from "@/lib/pnl";
import { apiUrl, wakeFetch, hh, inr, nice, num, pct, ratio, x2, type Rec, type Win } from "@/lib/tracker";
import { cx } from "@/utils/cx";

type Camp = [name: string, first: string, last: string];
// The key and defaults of the live tracker, so both pages keep one list.
const KEY = "tracker_campaigns";
// Meta campaigns sit under their own key: the live page drops anything that is not a sale period.
const META_KEY = "tracker_meta_campaigns";
const DEFAULTS: Camp[] = [["Dhanteras", "2026-10-30", "2026-11-06"], ["Black Friday", "2026-11-27", "2026-11-29"]];
const MAX_DAYS = 45;
const next = (iso: string) => parseDate(iso).add({ days: 1 }).toString();
const istToday = () => new Date(Date.now() + 5.5 * 3600_000).toISOString().slice(0, 10);

type Kind = "inr" | "num" | "dec" | "pct" | "pct2" | "x";
const fmt = (kind: Kind, v: number | null | undefined) =>
  v == null || !Number.isFinite(v) ? "—" : kind === "inr" ? inr(v) : kind === "num" ? num(v) : kind === "dec" ? v.toFixed(2) : kind === "pct" ? pct(v) : kind === "pct2" ? pct(v, 2) : x2(v);
/** The report's rows, as on the live page: a plain string opens a group; `true` marks a key line. */
const LINES: (string | [string, Kind, (t: Rec, p: Pnl) => number | null | undefined, boolean?])[] = [
  "Ad spend",
  ["Meta", "inr", (t) => t.meta_spend], ["Google", "inr", (t) => t.google_spend], ["Kwikchat", "inr", (t) => t.kwikchat_spend],
  ["Total ad spend", "inr", (t) => t.spend, true], ["Ad spend / order", "inr", (t) => ratio(t.spend, t.orders)], ["CAC (spend / new customer)", "inr", (t) => t.cac],
  "Sales",
  ["Gross sales", "inr", (t) => t.shopify_gross_sales], ["Discounts", "inr", (t) => t.shopify_discounts], ["Net sales", "inr", (t) => t.ql_net_sales],
  ["Total sales", "inr", (t) => t.shopify_total_sales, true],
  "Orders",
  ["Orders", "num", (t) => t.orders, true], ["Units", "num", (t) => t.units], ["Units per order", "dec", (t) => t.qty_per_order],
  ["AOV", "inr", (t) => t.aov, true], ["ASP", "inr", (t) => t.asp], ["Orders with a discount", "pct", (t) => t.discount_rate],
  "Traffic",
  ["Sessions", "num", (t) => t.sessions], ["Paid share of sessions", "pct", (t) => ratio(t.sessions_paid, t.sessions)], ["Conversion rate", "pct2", (t) => t.conversion_rate, true],
  "Customers",
  ["New customers", "num", (t) => t.new_customers], ["New customer %", "pct", (t) => ratio(t.new_customers, t.orders)], ["New customer sales", "inr", (t) => t.new_customer_revenue],
  "Efficiency",
  ["Blended ROAS (MER)", "x", (t) => t.mer, true], ["AMER (new-customer sales / spend)", "x", (t) => t.amer, true], ["Break-even ROAS (modelled)", "x", (_, p) => p.beRoas],
  "P&L (modelled)",
  ["Total sales", "inr", (_, p) => p.sales], ["Realisable sales", "inr", (_, p) => p.net], ["COGS", "inr", (_, p) => -p.cogs], ["Logistics", "inr", (_, p) => -p.logistics],
  ["Payment fees", "inr", (_, p) => -p.pgFees], ["Ad spend", "inr", (_, p) => -p.adSpend], ["GST on ad spend", "inr", (_, p) => -p.adGst],
  ["Exchanges", "inr", (_, p) => -p.exchangeCost], ["Silver coin", "inr", (_, p) => -p.coins],
  ["Contribution margin", "inr", (_, p) => p.cm, true], ["Contribution margin %", "pct", (_, p) => p.cmPct, true], ["Contribution / order", "inr", (_, p) => ratio(p.cm, p.orders)],
];

const chip = (on: boolean) => cx("flex h-8 cursor-pointer items-center gap-2 rounded-lg border px-3 text-body-2-medium whitespace-nowrap outline-none focus-visible:ring-2 focus-visible:ring-border-focus",
  on ? "border-text-primary bg-text-primary text-background-full" : "border-border-table bg-background-full text-text-secondary hover:bg-background-secondary-default");

/**
 * Campaigns, in one bar: type a name and pick the dates. A name that is exactly
 * a Meta campaign's shows that campaign's spend and sales; any other name can be
 * kept as a sale period, which reports the whole store for those days.
 */
export function CampaignsSection({ tick, open }: Win & { open: (tab: "tracker" | "pnl", first: string, last: string) => void }) {
  const [list, setList] = useState<Camp[]>(DEFAULTS);   // sale periods
  const [metas, setMetas] = useState<Camp[]>([]);       // Meta campaigns
  const [kind, setKind] = useState<"period" | "meta">("period");
  const [sel, setSel] = useState(0);
  const [armed, setArmed] = useState<string | null>(null); // the chip whose × was pressed once
  const [name, setName] = useState("");
  const [span, setSpan] = useState<{ start: string; end: string } | null>(null);
  const [msg, setMsg] = useState("");
  const [offer, setOffer] = useState(false); // the name is not a Meta campaign: offer a sale period
  const [busy, setBusy] = useState(false);
  const [day, setDay] = useState(""); // "" = the whole campaign in the hourly table
  const [got, setGot] = useState<{ key: string; total: Rec; days: { day: string; d: Rec }[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [a] = useAssumptions();

  const read = (k: string) => { try { const v = JSON.parse(localStorage.getItem(k) ?? "null"); return Array.isArray(v) ? (v.filter((c) => Array.isArray(c) && c.length === 3) as Camp[]) : null; } catch { return null; } };
  // Read after mount: the server render has no localStorage to read.
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { const p = read(KEY), m = read(META_KEY); if (p) setList(p); if (m) setMetas(m); }, []);
  const save = (k: "period" | "meta", next: Camp[]) => {
    (k === "period" ? setList : setMetas)(next);
    try { localStorage.setItem(k === "period" ? KEY : META_KEY, JSON.stringify(next)); } catch {}
  };
  const pick = (k: "period" | "meta", i: number) => { setKind(k); setSel(i); setDay(""); setArmed(null); };

  const c = kind === "period" ? list[sel] : undefined, mc = kind === "meta" ? metas[sel] : undefined, today = istToday();
  const lo = c?.[1], hi = c ? (c[2] < today ? c[2] : today) : undefined;
  const started = !!c && lo! <= today;
  const key = started ? `${lo}|${hi}|${tick}` : "";

  useEffect(() => {
    if (!key || !lo || !hi) return;
    let live = true;
    const days: string[] = [];
    for (let d = lo; d <= hi; d = next(d)) days.push(d);
    const get = (q: string) => wakeFetch(apiUrl(`hourly-tracker?compare=false&${q}`)).then((r) => (r.ok ? r.json() : Promise.reject(new Error(`the tracker API answered ${r.status}`))));
    const asks = [`day=${hi}${lo !== hi ? `&from_day=${lo}` : ""}`, ...days.map((d) => `day=${d}`)];
    (async () => {
      try {
        const out: Rec[] = [];
        // Four at a time, as the live page does, so a long campaign does not flood the API.
        for (let i = 0; i < asks.length; i += 4) out.push(...(await Promise.all(asks.slice(i, i + 4).map(get))));
        if (live) { setGot({ key, total: out[0], days: days.map((d, i) => ({ day: d, d: out[i + 1] })) }); setError(null); }
      } catch (e) { if (live) setError((e as Error).message); }
    })();
    return () => { live = false; };
  }, [key, lo, hi]);

  const tooLong = () => (span ? parseDate(span.end).compare(parseDate(span.start)) + 1 > MAX_DAYS : false);
  const search = async () => {
    const n = name.trim();
    setOffer(false);
    if (!n || !span) return setMsg("Type a name and pick the first and last day.");
    setBusy(true); setMsg("");
    try {
      const hit = (await findMeta(n))[0];
      if (!hit) { setMsg(`No Meta campaign is named exactly “${n}”. The whole name has to match; upper and lower case do not matter.`); setOffer(true); return; }
      // Kept under Meta's own spelling, whatever case was typed.
      save("meta", [...metas, [hit.name, span.start, span.end]]);
      pick("meta", metas.length); setName(""); setSpan(null);
    } catch (e) { setMsg(`Could not search: ${(e as Error).message}.`); } finally { setBusy(false); }
  };
  const keepAsPeriod = () => {
    if (!span) return;
    if (tooLong()) return setMsg(`A sale period can cover at most ${MAX_DAYS} days.`);
    save("period", [...list, [name.trim(), span.start, span.end]]);
    pick("period", list.length); setName(""); setSpan(null); setMsg(""); setOffer(false);
  };
  const remove = (k: "period" | "meta", i: number) => {
    if (armed !== `${k}${i}`) return setArmed(`${k}${i}`); // the first press only asks
    save(k, (k === "period" ? list : metas).filter((_, j) => j !== i));
    setArmed(null); setDay("");
    if (kind === k && sel >= i && sel > 0) setSel(sel - 1);
  };

  const ready = got?.key === key ? got : null;
  const cols = ready ? [{ label: "Total", t: (ready.total.today ?? {}) as Rec }, ...ready.days.map((x) => ({ label: nice(x.day), t: (x.d.today ?? {}) as Rec }))].map((x) => ({ ...x, p: computePnl(x.t, a) })) : [];
  const report: Col[] = [
    { h: c?.[0] ?? "Campaign", cell: (r) => <span className={r.sec ? "text-caption-1-medium text-text-tertiary uppercase" : r.keyLine ? "text-body-medium text-text-primary" : undefined}>{r.label}</span> },
    ...cols.map((col, i): Col => ({ h: col.label, cell: (r) => (r.sec ? "" : <span className={cx((r.keyLine || i === 0) && "text-body-medium text-text-primary")}>{fmt(r.kind, r.get(col.t, col.p))}</span>) })),
  ];
  const src = ready ? (day ? ready.days.find((x) => x.day === day)?.d : ready.total) : null;

  const chips: ["period" | "meta", Camp, number][] = [...list.map((x, i) => ["period", x, i] as ["period", Camp, number]), ...metas.map((x, i) => ["meta", x, i] as ["meta", Camp, number])];

  return (
    <div className="flex flex-col gap-6">
      <form className="flex flex-col gap-2" onSubmit={(e) => { e.preventDefault(); search(); }}>
        <div className="flex flex-wrap items-center gap-2">
          <InputBase size="small" type="search" aria-label="Campaign name" placeholder="Meta campaign name, or a name for a sale period" leadingIcon={RiSearchLine}
                     fieldClassName="w-full max-w-[460px]" value={name} onChange={(e) => { setName(e.target.value); setOffer(false); }} />
          <DateRangePicker aria-label="Campaign dates" placeholder="First and last day" value={span ? { start: parseDate(span.start), end: parseDate(span.end) } : null}
                           onChange={(v) => v && setSpan({ start: v.start.toString(), end: v.end.toString() })} />
          <Button type="submit" variant="primary" size="small" disabled={busy}>{busy ? "Searching…" : "Search"}</Button>
        </div>
        {msg && (
          <p role="alert" className="flex flex-wrap items-center gap-2 text-body-regular text-text-secondary">
            {msg}
            {offer && <Button variant="secondary" size="small" onClick={keepAsPeriod}>Keep “{name.trim()}” as a sale period instead</Button>}
          </p>
        )}
        {!msg && <p className="text-body-2-medium text-text-tertiary">A name that is exactly a Meta campaign&rsquo;s shows that campaign&rsquo;s spend and sales for the dates. Any other name can be kept as a sale period, which reports the whole store.</p>}
      </form>

      <div className="flex flex-wrap items-center gap-2">
        {chips.length === 0 && <p className="text-body-regular text-text-tertiary">Nothing saved yet. Search above.</p>}
        {chips.map(([k, x, i]) => {
          const on = kind === k && sel === i;
          return (
            <span key={`${k}${x[0]}${x[1]}${x[2]}`} className={cx(chip(on), "pe-1")}>
              <button type="button" aria-pressed={on} className="flex cursor-pointer items-center gap-2 outline-none" onClick={() => pick(k, i)}>
                <Chip variant="subtle" color={k === "meta" ? "blue" : "neutral"}>{k === "meta" ? "Meta" : "Sale period"}</Chip>
                <span className="max-w-[280px] truncate">{x[0]}</span><span className="opacity-60">{nice(x[1])} – {nice(x[2])}</span>
              </button>
              <button type="button" aria-label={`Remove ${x[0]}`} onClick={() => remove(k, i)}
                      className="flex h-6 cursor-pointer items-center rounded-md px-1 opacity-70 outline-none hover:opacity-100 focus-visible:ring-2 focus-visible:ring-border-focus">
                {armed === `${k}${i}` ? "remove?" : <RiCloseLine className="size-4" aria-hidden />}
              </button>
            </span>
          );
        })}
      </div>

      {mc && <MetaCampaignResult name={mc[0]} from={mc[1]} to={mc[2]} tick={tick} />}
      {c && !started && <p className="text-body-regular text-text-tertiary">This campaign has not started yet.</p>}
      {error && !ready && <p className="text-body-regular text-text-error-primary">Could not load the campaign: {error}.</p>}
      {started && !ready && !error && <Skeleton className="h-64 w-full rounded-2xl" />}

      {ready && c && <>
        <Block title={c[0]} note={`${nice(c[1])} – ${nice(c[2])}${c[2] > today ? " · running" : ""} · P&L rows use the assumptions set on Live P&L`}
               aside={<span className="flex flex-wrap gap-2">
                 <Button variant="secondary" size="small" onClick={() => open("tracker", lo!, hi!)}>Open in Hourly Tracker</Button>
                 <Button variant="secondary" size="small" onClick={() => open("pnl", lo!, hi!)}>Open full P&L</Button>
               </span>}>
          <DataTable label={`Campaign ${c[0]}`} limit={LINES.length}
                     rows={LINES.map((l) => (typeof l === "string" ? { sec: true, label: l } : { label: l[0], kind: l[1], get: l[2], keyLine: l[3] }))} cols={report} />
        </Block>

        <Block title={`By the hour · ${day ? nice(day) : "all days, by hour of day"}`}>
          <div className="flex flex-wrap gap-2">
            {[["", "Whole campaign"], ...ready.days.map((x) => [x.day, nice(x.day)])].map(([d, l]) => (
              <button key={d} type="button" aria-pressed={d === day} className={chip(d === day)} onClick={() => setDay(d)}>{l}</button>
            ))}
          </div>
          <DataTable label={`Campaign hourly ${day || `${lo} to ${hi}`}`} rows={(src?.rows ?? []) as Rec[]} cols={[
            { h: "Hour", cell: (r) => hh(r.hour_of_day) },
            { h: "Meta", cell: (r) => inr(r.meta_spend) }, { h: "Google", cell: (r) => inr(r.google_spend) }, { h: "Kwikchat", cell: (r) => inr(r.kwikchat_spend) },
            { h: "Ad spend", cell: (r) => inr(r.spend) }, { h: "Total sales", cell: (r) => inr(r.shopify_total_sales) }, { h: "Orders", cell: (r) => num(r.orders) },
            { h: "AOV", cell: (r) => inr(r.aov) }, { h: "Sessions", cell: (r) => num(r.sessions) }, { h: "Conv. rate", cell: (r) => pct(r.conversion_rate, 2) },
            { h: "ROAS", cell: (r) => fmt("x", r.mer) }, { h: "New cust.", cell: (r) => num(r.new_customers) }, { h: "Contribution", cell: (r) => inr(computePnl(r, a).cm) },
          ]} />
        </Block>
      </>}
    </div>
  );
}
