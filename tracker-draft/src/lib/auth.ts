"use client";

import { useCallback, useEffect, useState } from "react";
import { apiUrl, wakeFetch } from "@/lib/tracker";

/** Google OAuth web client id. Empty = no sign-in: the tracker is open, as before. */
export const GOOGLE_CLIENT_ID = process.env.NEXT_PUBLIC_GOOGLE_CLIENT_ID ?? "";
const KEY = "tracker_google_token";

export type Me = { enabled: boolean; email?: string; name?: string; picture?: string; /** "admin", or the name of a role an admin made. */ role?: string; sections: string[]; all_sections: string[] };

/** The stored Google ID token, or null once it has expired (they last an hour). */
export function token(): string | null {
  try {
    const t = localStorage.getItem(KEY);
    if (!t) return null;
    const exp = JSON.parse(atob(t.split(".")[1].replace(/-/g, "+").replace(/_/g, "/"))).exp as number;
    return exp * 1000 > Date.now() + 30_000 ? t : null;
  } catch { return null; }
}
export const authHeaders = (): Record<string, string> => { const t = token(); return t ? { Authorization: `Bearer ${t}` } : {}; };
export const saveToken = (t: string) => { try { localStorage.setItem(KEY, t); } catch {} };
export const clearToken = () => { try { localStorage.removeItem(KEY); } catch {} };

/** GET or POST the access API as the signed-in person; throws the API's own message. */
export async function accessApi<T>(path: string, body?: unknown, onWaiting?: () => void): Promise<T> {
  const r = await wakeFetch(apiUrl(`tracker-access/${path}`), {
    method: body === undefined ? "GET" : "POST",
    headers: { ...authHeaders(), ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
    body: body === undefined ? undefined : JSON.stringify(body),
  }, onWaiting);
  if (!r.ok) throw Object.assign(new Error((await r.json().catch(() => null))?.detail ?? `the tracker API answered ${r.status}`), { status: r.status });
  return r.json();
}

export type Access =
  /** `waking`: the backend was asleep and is being started. */
  | { state: "loading"; waking?: boolean }
  | { state: "signed-out"; message?: string }
  | { state: "denied"; message: string }
  | { state: "error"; message: string }
  /** `me.enabled === false` means sign-in is switched off and everything shows. */
  | { state: "ok"; me: Me };

/** Who is signed in and what they may open. `check` re-asks, after a sign-in or sign-out. */
export function useAccess(): [Access, () => void] {
  const [access, setAccess] = useState<Access>({ state: "loading" });
  const [n, setN] = useState(0);
  useEffect(() => {
    let live = true;
    accessApi<Me>("me", undefined, () => live && setAccess({ state: "loading", waking: true }))
      .then((me) => live && setAccess({ state: "ok", me }))
      .catch((e: Error & { status?: number }) => {
        if (!live) return;
        if (e.status === 401) { const had = !!token(); clearToken(); setAccess({ state: "signed-out", message: had ? e.message : undefined }); }
        else if (e.status === 403) setAccess({ state: "denied", message: e.message });
        else setAccess({ state: "error", message: e.message });
      });
    return () => { live = false; };
  }, [n]);
  return [access, useCallback(() => { setAccess({ state: "loading" }); setN((x) => x + 1); }, [])];
}
