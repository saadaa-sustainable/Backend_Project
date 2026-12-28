"use client";

import { useEffect, useState } from "react";

/** A row of whatever the tracker API returned; each section reads the fields it names. */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type Rec = Record<string, any>;

export const inr = (v: number | null | undefined) => (v == null ? "—" : `${v < 0 ? "-" : ""}₹${Math.abs(Math.round(v)).toLocaleString("en-IN")}`);
export const num = (v: number | null | undefined) => (v == null ? "—" : Math.round(v).toLocaleString("en-IN"));
/** A 0..1 share as a percentage. */
export const pct = (v: number | null | undefined, digits = 1) => (v == null ? "—" : `${(v * 100).toFixed(digits)}%`);
export const x2 = (v: number | null | undefined) => (v == null || !Number.isFinite(v) ? "—" : `${v.toFixed(2)}x`);
export const hh = (h: number) => `${String(h).padStart(2, "0")}:00`;
// A date can be absent: a Kwikchat account with no file uploaded yet has none.
export const nice = (iso: string | null | undefined) => (iso ? new Date(iso.slice(0, 10) + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short" }) : "—");
export const ratio = (a: number | null | undefined, b: number | null | undefined) => (a != null && b ? a / b : null);

export type Delta = { text: string; color: "lime" | "rose" | "neutral" };
/** The change against a comparison, and whether it is good news. */
export function delta(now: number | null | undefined, then: number | null | undefined, goodWhen: "up" | "down" | "none" = "up"): Delta | undefined {
  if (now == null || !then) return undefined;
  const change = ((now - then) / then) * 100;
  // Colour follows the sign: a rise is green and a fall is red, whatever the metric.
  void goodWhen;
  const good = Math.abs(change) < 0.05 ? null : change > 0;
  return { text: `${change > 0 ? "+" : ""}${change.toFixed(1)}%`, color: good === null ? "neutral" : good ? "lime" : "rose" };
}

/** What every section is asked to show: the window, the comparison, and a refresh counter. */
export type Win = {
  /** Last day of the window; null = today, as the API decides. */
  day: string | null;
  /** First day when the window is wider than one day. */
  from: string | null;
  /** The comparison as query text ("", "&compare=false", "&compare_to=…"). */
  cmp: string;
  /** The same choice, for sections that ask for the comparison window themselves. */
  cmpMode: "prev" | "week" | "custom" | "none";
  cmpRange: { start: string; end: string } | null;
  tick: number;
};
/** The window as a query string. Sections that cannot take a range or a comparison leave them off. */
export const winQs = (w: Win, opts: { range?: boolean; cmp?: boolean } = { range: true }) => {
  const s = [w.day && `day=${w.day}`, opts.range && w.day && w.from && `from_day=${w.from}`, opts.cmp && w.cmp.slice(1)].filter(Boolean).join("&");
  return s ? `?${s}` : "";
};
console.assert(winQs({ day: "2026-12-10", from: "2026-12-04", cmp: "&compare=false", cmpMode: "none", cmpRange: null, tick: 0 }, { range: true, cmp: true }) === "?day=2026-12-10&from_day=2026-12-04&compare=false", "winQs");

export const istToday = () => new Date(Date.now() + 5.5 * 3600e3).toISOString().slice(0, 10);
export const shiftDay = (iso: string, n: number) => new Date(Date.parse(`${iso}T00:00:00Z`) + n * 864e5).toISOString().slice(0, 10);

/** The comparison as a window of its own, for an endpoint that answers one window at a time.
 *  `base` is the day a section shows when none is picked, if that is not today. null = no comparison. */
export function cmpWin(w: Win, base?: string | null): Win | null {
  const end = w.day ?? base ?? istToday(), start = w.from ?? end;
  const len = Math.round((Date.parse(end) - Date.parse(start)) / 864e5) + 1;
  const win = (day: string, from: string | null): Win => ({ ...w, day, from: from && from !== day ? from : null });
  if (w.cmpMode === "none") return null;
  if (w.cmpMode === "custom" && w.cmpRange) return win(w.cmpRange.end, w.cmpRange.start);
  if (w.cmpMode === "week") return win(shiftDay(end, -7), shiftDay(start, -7));
  return win(shiftDay(start, -1), shiftDay(start, -len));
}
{
  const w: Win = { day: "2026-12-10", from: "2026-12-04", cmp: "", cmpMode: "prev", cmpRange: null, tick: 0 };
  const got = (x: Win | null) => x && `${x.from}..${x.day}`;
  console.assert(got(cmpWin(w)) === "2026-11-27..2026-12-03" && got(cmpWin({ ...w, from: null })) === "null..2026-12-09"
    && got(cmpWin({ ...w, cmpMode: "week" })) === "2026-11-27..2026-12-03" && got(cmpWin({ ...w, day: null, from: null, cmpMode: "week" }, "2026-12-08")) === "null..2026-12-01"
    && cmpWin({ ...w, cmpMode: "none" }) === null, "cmpWin");
}
/** A window in words: "27 Dec" or "20 Dec – 27 Dec". */
export const winLabel = (w: Win) => (w.from ? `${nice(w.from)} – ${nice(w.day)}` : nice(w.day));
/** Whether a window is still filling up, i.e. it ends today. */
export const isLive = (w: Win, base?: string | null) => (w.day ?? base ?? istToday()) >= istToday();

/** One sentence saying what a section is compared with, and how far the comparison can be trusted. */
export const cmpNote = (cw: Win | null, live: boolean, sameHours = false) => (!cw ? null
  : `Compared with ${winLabel(cw)}${sameHours ? ", same hours" : live ? ", a finished day. This one is still filling up, so counts show that day's figure without a change" : ""}.`);

/** A KPI's comparison: what the figure was, and the change. `fair` false is a count still
 *  filling up set against a finished day: the figure is shown, without a verdict. */
export const versus = (now: number | null | undefined, then: number | null | undefined, format: (v: number) => string, when: string, fair = true) =>
  (then == null ? {} : { delta: fair ? delta(now, then) : undefined, note: `${format(then)} ${when}` });

/** A Meta ad account as the team knows it: which line it advertises.
 *  shortcut: matched on the account's name, move to config if a third account needs a label. */
export const acctLabel = (name: string) => (/raho/i.test(name) ? "Women" : /fourth/i.test(name) ? "Men" : name);
console.assert(acctLabel("Raho Saadaa") === "Women" && acctLabel("Fourth Ad Account - SD") === "Men" && acctLabel("Other") === "Other", "acctLabel");

/** Where the tracker API is.
 *
 *  Under `next dev` / `next start` it is this page's own proxy. The STATIC
 *  build has no server to proxy with, so the browser calls the backend
 *  itself, the way the old tracker did: `?api=` (remembered), else what
 *  was remembered, else the dev API on localhost and the real backend
 *  anywhere else. That origin must be in EXTRA_APP_ORIGINS on the backend. */
export function apiUrl(path: string) {
  if (process.env.NEXT_PUBLIC_TRACKER_STATIC !== "1") return `/api/tracker/${path}`;
  let base = "";
  try {
    const asked = new URLSearchParams(location.search).get("api");
    if (asked) localStorage.setItem("tracker_api", asked);
    base = asked || localStorage.getItem("tracker_api") || "";
  } catch {}
  if (!base) base = /^(localhost|127\.0\.0\.1)$/.test(location.hostname) ? "http://localhost:8002" : "https://backend-project-mlk9.onrender.com";
  return `${base.replace(/\/+$/, "")}/admin/analytics/${path}`;
}

/** `fetch` that waits for a sleeping backend instead of failing.
 *
 *  Render's free tier stops the backend after 15 idle minutes. The first
 *  request then starts it again, which takes up to a minute, and until it
 *  is up the request fails outright or comes back 502/503. So a GET is
 *  asked again every 3 seconds for up to 2 minutes; `onWaiting` fires on
 *  the first miss so the page can say what it is waiting for. Anything
 *  that is not a GET is sent once: repeating a write could apply it twice. */
export async function wakeFetch(url: string, init?: RequestInit, onWaiting?: () => void): Promise<Response> {
  if ((init?.method ?? "GET") !== "GET") return fetch(url, init);
  const until = Date.now() + 120_000;
  for (;;) {
    try {
      const r = await fetch(url, init);
      if (![502, 503, 504].includes(r.status) || Date.now() > until) return r;
    } catch (e) {
      if (Date.now() > until) throw e;
    }
    onWaiting?.();
    await new Promise((done) => setTimeout(done, 3000));
  }
}

/** GET one tracker endpoint. `null` waits. */
export function useApi<T = Rec>(path: string | null, tick = 0) {
  const [state, setState] = useState<{ data: T | null; error: string | null; loading: boolean }>({ data: null, error: null, loading: !!path });
  useEffect(() => {
    if (!path) return;
    let live = true;
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setState((s) => ({ ...s, loading: true }));
    wakeFetch(apiUrl(path))
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`the tracker API answered ${r.status}`))))
      .then((data: T) => live && setState({ data, error: null, loading: false }))
      .catch((e: Error) => live && setState((s) => ({ ...s, error: e.message, loading: false })));
    return () => { live = false; };
  }, [path, tick]);
  return state;
}
