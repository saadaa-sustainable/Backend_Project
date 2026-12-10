"use client";

import { useEffect, useState } from "react";
import { fetchMonthlyReport, type MonthlyKpi, type MonthlyReportResponse } from "@/lib/api";
import { theme } from "@/lib/theme";
import { FieldLabel, Segmented, SectionHeader } from "./SectionChrome";

/** Lakh and crore for the big figures, as the team's own report writes them. */
function fmt(v: number | null, unit: MonthlyKpi["unit"]): string {
  if (v === null) return "—";
  if (unit === "pct") return `${v.toFixed(v < 10 ? 1 : 0)}%`;
  if (unit === "x") return v.toFixed(2);
  const big = Math.abs(v) >= 1e7 ? `${(v / 1e7).toFixed(2)}Cr` : Math.abs(v) >= 1e5 ? `${(v / 1e5).toFixed(1)}L` : Math.round(v).toLocaleString("en-IN");
  return unit === "inr" ? `₹${big}` : big;
}

/** How much of the target was met: actual ÷ target, turned over when lower is better. */
function achieved(k: MonthlyKpi, v: number | null): number | null {
  if (v === null || !k.target) return null;
  if (k.higher_is_better) return (v / k.target) * 100;
  return v > 0 ? (k.target / v) * 100 : null;
}

// Status colours, always beside the % in text: met, close, short.
const tone = (pct: number) => (pct >= 100 ? theme.successText : pct >= 70 ? theme.warningMid : theme.errorMid);

/** The KPI over the months on the page, with the target as a dashed line. */
function Spark({ k, values, at }: { k: MonthlyKpi; values: (number | null)[]; at: number }) {
  const pts = values.map((v, i) => ({ v, i })).filter((p): p is { v: number; i: number } => p.v !== null);
  if (pts.length < 2) return <span className="text-[11px] text-text-tertiary">not enough months</span>;
  const W = 150, H = 34, pad = 4;
  const all = [...pts.map((p) => p.v), k.target];
  const lo = Math.min(...all), hi = Math.max(...all), span = hi - lo || 1;
  const x = (i: number) => pad + (i / (values.length - 1)) * (W - 2 * pad);
  const y = (v: number) => H - pad - ((v - lo) / span) * (H - 2 * pad);
  const last = achieved(k, values[at]);
  const color = last === null ? theme.textTertiary : tone(last);
  return (
    <svg width={W} height={H} role="img"
         aria-label={`${k.name} by month: ${pts.map((p) => fmt(p.v, k.unit)).join(", ")}; target ${fmt(k.target, k.unit)}`}>
      <line x1={pad} x2={W - pad} y1={y(k.target)} y2={y(k.target)} stroke={theme.borderPrimary} strokeDasharray="3 3" />
      <polyline fill="none" stroke={color} strokeWidth={2} points={pts.map((p) => `${x(p.i)},${y(p.v)}`).join(" ")} />
      {pts.map((p) => (
        <circle key={p.i} cx={x(p.i)} cy={y(p.v)} r={p.i === at ? 4 : 2.5} fill={color} stroke={theme.bgWhite} strokeWidth={p.i === at ? 2 : 0}>
          <title>{`${fmt(p.v, k.unit)}`}</title>
        </circle>
      ))}
    </svg>
  );
}

const th = "border-b border-r border-border-primary bg-bg-surface px-3 py-2 text-left text-[10px] font-semibold uppercase tracking-[0.07em] text-text-tertiary";
const td = "border-b border-r border-border-primary px-3 py-2.5 align-middle";

export function MonthlyReport() {
  const [data, setData] = useState<MonthlyReportResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [month, setMonth] = useState<string | null>(null);
  useEffect(() => {
    fetchMonthlyReport().then(setData).catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, []);

  if (error) return <div className="p-4 text-[13px] text-error-text">Could not load the monthly report: {error}</div>;
  if (!data) return <div className="p-4 text-[13px] text-text-tertiary">Loading…</div>;

  const name = (m: string) => new Date(m + "T00:00:00").toLocaleDateString("en-IN", { month: "short", year: "numeric" });
  // Open on the last complete month: the running one is only to date.
  const closed = data.months.filter((m) => m !== data.open_month);
  const picked = month ?? closed[closed.length - 1] ?? data.months[data.months.length - 1];
  const at = data.months.indexOf(picked);
  const groups = [...new Set(data.kpis.map((k) => k.group))];

  return (
    <div className="flex flex-col gap-4">
      <SectionHeader title="Monthly Report">
        <FieldLabel className="!inline">Month</FieldLabel>
        <Segmented
          options={data.months.map((m) => ({ value: m, label: name(m) + (m === data.open_month ? " · to date" : "") }))}
          value={picked}
          onChange={setMonth}
        />
      </SectionHeader>

      {groups.map((g) => {
        const kpis = data.kpis.filter((k) => k.group === g);
        const reported = kpis.filter((k) => k.values[at] !== null).length;
        return (
          <div key={g}>
            <div className="mb-2 flex items-baseline justify-between">
              <FieldLabel>{g} · {name(picked)}</FieldLabel>
              <span className="text-[11px] text-text-tertiary">{reported}/{kpis.length} with data</span>
            </div>
            <div className="overflow-x-auto border-l border-t border-border-primary">
              <table className="w-full border-separate border-spacing-0 bg-bg-white text-[13px]">
                <thead>
                  <tr>
                    <th className={th}>KPI</th>
                    <th className={`${th} text-right`}>Target</th>
                    <th className={`${th} text-right`}>Actual</th>
                    <th className={th}>Target met</th>
                    <th className={th}>Trend · {name(data.months[0])} to {name(data.months[data.months.length - 1])}</th>
                    <th className={th}>How it is made</th>
                  </tr>
                </thead>
                <tbody>
                  {kpis.map((k) => {
                    const v = k.values[at];
                    const pct = achieved(k, v);
                    return (
                      <tr key={k.key}>
                        <td className={td}>
                          <div className="font-medium text-text-primary">{k.name}</div>
                          <div className="mt-1 flex gap-1.5 text-[10.5px]">
                            <span className={`px-1.5 py-0.5 ${k.kind === "Output" ? "bg-blue-500/10 text-info-text" : "bg-yellow-500/20 text-warning-text"}`}>{k.kind}</span>
                            <span className="bg-bg-surface px-1.5 py-0.5 text-text-secondary">{k.higher_is_better ? "Higher is better" : "Lower is better"}</span>
                          </div>
                        </td>
                        <td className={`${td} text-right tabular-nums text-text-secondary`}>{fmt(k.target, k.unit)}</td>
                        <td className={`${td} text-right text-[15px] font-semibold tabular-nums`}>{fmt(v, k.unit)}</td>
                        <td className={td}>
                          {pct === null ? <span className="text-text-tertiary">No data for this month</span> : (
                            <div className="flex items-center gap-2">
                              <div className="h-1.5 w-28 bg-bg-muted">
                                <div className="h-1.5" style={{ width: `${Math.min(pct, 100)}%`, backgroundColor: tone(pct) }} />
                              </div>
                              <span className="tabular-nums font-medium">{Math.round(pct)}%</span>
                              <span className="text-[11px] text-text-tertiary">{pct >= 100 ? "met" : pct >= 70 ? "close" : "short"}</span>
                            </div>
                          )}
                        </td>
                        <td className={td}><Spark k={k} values={k.values} at={at} /></td>
                        <td className={`${td} max-w-[26rem] text-[11.5px] leading-snug text-text-secondary`}>{k.formula}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        );
      })}
    </div>
  );
}
