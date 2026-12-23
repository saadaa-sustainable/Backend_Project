"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Chip } from "@/components/base/badges/chip";
import { Button } from "@/components/base/buttons/button";
import { Checkbox } from "@/components/base/checkbox/checkbox";
import { Input } from "@/components/base/input/input";
import { SegmentedControl, SegmentedControlItem } from "@/components/base/segmented-control/segmented-control";
import { Block } from "@/components/tracker/kit";
import { GOOGLE_CLIENT_ID, accessApi, clearToken, saveToken, type Access } from "@/lib/auth";

type GoogleId = { initialize: (o: object) => void; renderButton: (el: HTMLElement, o: object) => void; prompt: () => void; disableAutoSelect: () => void };
const gsi = () => (window as unknown as { google?: { accounts: { id: GoogleId } } }).google?.accounts.id;

// Google's library must be set up once per page and asked for a sign-in
// once: React runs an effect twice in development, and a second
// initialize() or prompt() is what makes it log "only one
// navigator.credentials.get request may be outstanding".
let onGoogleToken: () => void = () => {};
let googleReady = false;

/** Google's own sign-in button. `onToken` runs once the ID token it returns is stored. */
function GoogleButton({ onToken }: { onToken: () => void }) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    onGoogleToken = onToken;
    const draw = () => {
      const g = gsi();
      if (!g || !box.current) return;
      if (!googleReady) {
        googleReady = true;
        g.initialize({ client_id: GOOGLE_CLIENT_ID, auto_select: true, callback: (r: { credential: string }) => { saveToken(r.credential); onGoogleToken(); } });
        g.prompt();
      }
      g.renderButton(box.current, { theme: "outline", size: "large", text: "signin_with", shape: "pill" });
    };
    if (gsi()) { draw(); return; }
    const SRC = "https://accounts.google.com/gsi/client";
    let s = document.querySelector<HTMLScriptElement>(`script[src="${SRC}"]`);
    if (!s) { s = document.createElement("script"); s.src = SRC; s.async = true; document.head.appendChild(s); }
    s.addEventListener("load", draw);
    return () => s.removeEventListener("load", draw);
  }, [onToken]);
  return <div ref={box} />;
}

export function signOut(recheck: () => void) { clearToken(); gsi()?.disableAutoSelect(); recheck(); }

/** What stands in for the tracker until someone with access is signed in. */
export function AccessGate({ access, recheck }: { access: Exclude<Access, { state: "ok" }>; recheck: () => void }) {
  return (
    <main className="flex min-h-screen items-center justify-center p-6">
      <section className="flex w-full max-w-sm flex-col items-center gap-4 rounded-2xl border border-border-table p-8 text-center">
        <h1 className="text-title-2-medium text-text-primary">Live Tracker</h1>
        {access.state === "loading" && <p className="text-body-regular text-text-secondary">
          {access.waking ? "Starting the server. It sleeps when nobody is using it, so this can take about a minute…" : "Checking your access…"}
        </p>}
        {access.state === "signed-out" && <>
          <p className="text-body-regular text-text-secondary">{access.message ?? "Sign in with your Google account to open the tracker."}</p>
          {GOOGLE_CLIENT_ID ? <GoogleButton onToken={recheck} />
            : <p className="text-body-regular text-text-error-primary">Sign-in is switched on for the API but this page was built without a Google client id.</p>}
        </>}
        {access.state === "denied" && <>
          <p className="text-body-regular text-text-secondary">{access.message}</p>
          <p className="text-body-regular text-text-tertiary">Ask an admin to add this email, or sign in with another account.</p>
          <Button variant="secondary" size="small" onClick={() => signOut(recheck)}>Use another account</Button>
        </>}
        {access.state === "error" && <>
          <p className="text-body-regular text-text-secondary">Could not check your access: {access.message}</p>
          <Button variant="secondary" size="small" onClick={recheck}>Try again</Button>
        </>}
      </section>
    </main>
  );
}

type Role = { name: string; sections: string[] };
type User = { email: string; role: string };
type List = { roles: Role[]; users: User[]; fixed_admins: string[] };
const ROLE_NAME = /^[A-Za-z0-9][A-Za-z0-9 &/_-]{0,39}$/;
const EMAIL = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

/** Runs saves one at a time, in the order made: two in flight could land
 *  the other way round and leave the older one stored. */
function useInOrder() {
  const last = useRef<Promise<unknown>>(Promise.resolve());
  return useCallback((job: () => Promise<unknown>) => { last.current = last.current.then(job, job); }, []);
}

/** Admin only: the roles and the sections each opens, and who holds which role. */
export function AccessSection({ sections }: { sections: { id: string; label: string }[] }) {
  const [list, setList] = useState<List | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [newRole, setNewRole] = useState("");
  const [email, setEmail] = useState("");
  const [emailRole, setEmailRole] = useState("admin");
  const run = (p: Promise<List>) => p.then((l) => { setList(l); setError(null); }).catch((e: Error) => setError(e.message));
  useEffect(() => { run(accessApi<List>("users")); }, []);
  // Ticks arrive faster than the API answers. The page is changed first and
  // the save follows, so a second tick builds on the first instead of on a
  // stale list; only a failure brings the server's copy back.
  const inOrder = useInOrder();
  const change = (next: List, path: string, body: unknown) => {
    setList(next);
    inOrder(() => accessApi<List>(path, body).then(() => setError(null))
      .catch((e: Error) => { setError(e.message); run(accessApi<List>("users")); }));
  };
  const roles = list?.roles ?? [];
  const roleNames = ["admin", ...roles.map((r) => r.name)];
  const holders = (name: string) => (list?.users ?? []).filter((u) => u.role === name).length;

  const pickRole = (label: string, value: string, onChange: (v: string) => void) => (
    <SegmentedControl aria-label={label} selectedKeys={new Set([value])}
                      onSelectionChange={(keys) => { const k = [...keys][0]; if (k) onChange(String(k)); }}>
      {roleNames.map((n) => <SegmentedControlItem key={n} id={n}>{n === "admin" ? "Admin" : n}</SegmentedControlItem>)}
    </SegmentedControl>
  );

  return (
    <>
      {error && <p role="alert" className="text-body-regular text-text-error-primary">{error}</p>}
      <Block title="Roles" note="A role is a set of sections. Tick what its people should see; a change is saved as you make it.">
        <div className="rounded-2xl border border-border-table">
          <div className="flex flex-wrap items-center gap-3 border-b border-separator-border p-4">
            <span className="text-body-medium text-text-primary">Admin</span>
            <Chip variant="subtle" color="blue">Built in</Chip>
            <span className="text-body-regular text-text-tertiary">Sees every section and manages roles and people.</span>
          </div>
          {roles.map((r) => (
            <div key={r.name} className="flex flex-col gap-3 border-b border-separator-border p-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <span className="flex items-center gap-3">
                  <span className="text-body-medium text-text-primary">{r.name}</span>
                  <span className="text-body-regular text-text-tertiary">{holders(r.name)} {holders(r.name) === 1 ? "person" : "people"} · {r.sections.length} of {sections.length} sections</span>
                </span>
                <Button variant="ghost" size="small" disabled={holders(r.name) > 0}
                        onClick={() => run(accessApi<List>("roles/remove", { name: r.name }))}>
                  {holders(r.name) > 0 ? "In use" : `Delete ${r.name}`}
                </Button>
              </div>
              <div className="flex flex-wrap gap-x-5 gap-y-2">
                {sections.map((s) => (
                  <Checkbox key={s.id} isSelected={r.sections.includes(s.id)}
                            onChange={(on) => {
                              const next = on ? [...r.sections, s.id] : r.sections.filter((x) => x !== s.id);
                              change({ ...list!, roles: roles.map((x) => (x.name === r.name ? { ...x, sections: next } : x)) }, "roles", { name: r.name, sections: next });
                            }}>
                    {s.label}
                  </Checkbox>
                ))}
              </div>
            </div>
          ))}
          <div className="flex flex-wrap items-end gap-2 p-4">
            <Input aria-label="New role name" placeholder="New role, e.g. Marketing" value={newRole} onChange={setNewRole} />
            <Button size="small" disabled={!ROLE_NAME.test(newRole.trim()) || roleNames.some((n) => n.toLowerCase() === newRole.trim().toLowerCase())}
                    onClick={() => { run(accessApi<List>("roles", { name: newRole.trim(), sections: [] })); setNewRole(""); }}>Add role</Button>
          </div>
        </div>
      </Block>
      <Block title="People" note={list ? `${list.users.length + list.fixed_admins.length} with access · each signs in with their Google account` : "Loading…"}>
        <div className="rounded-2xl border border-border-table">
          {(list?.fixed_admins ?? []).map((e) => (
            <div key={e} className="flex flex-wrap items-center gap-3 border-b border-separator-border p-4">
              <span className="text-body-medium text-text-primary">{e}</span>
              <Chip variant="subtle" color="blue">Admin · set on the server</Chip>
            </div>
          ))}
          {(list?.users ?? []).map((u) => (
            <div key={u.email} className="flex flex-wrap items-center justify-between gap-3 border-b border-separator-border p-4">
              <span className="flex flex-wrap items-center gap-3">
                <span className="text-body-medium text-text-primary">{u.email}</span>
                {!roleNames.includes(u.role) && <Chip variant="subtle" color="rose">Role {u.role} was deleted · sees nothing</Chip>}
              </span>
              <span className="flex flex-wrap items-center gap-2">
                {pickRole(`Role for ${u.email}`, u.role, (role) => change({ ...list!, users: list!.users.map((x) => (x.email === u.email ? { ...x, role } : x)) }, "users", { email: u.email, role }))}
                <Button variant="ghost" size="small" onClick={() => run(accessApi<List>("users/remove", { email: u.email }))}>Remove</Button>
              </span>
            </div>
          ))}
          <div className="flex flex-wrap items-end gap-2 p-4">
            <Input aria-label="Email" type="email" placeholder="name@company.com" value={email} onChange={setEmail} />
            {pickRole("Role for the new person", emailRole, setEmailRole)}
            <Button size="small" disabled={!EMAIL.test(email.trim())}
                    onClick={() => { run(accessApi<List>("users", { email: email.trim(), role: emailRole })); setEmail(""); }}>Add person</Button>
          </div>
        </div>
      </Block>
    </>
  );
}
