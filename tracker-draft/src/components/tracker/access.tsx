"use client";

import { useEffect, useRef, useState } from "react";
import { Chip } from "@/components/base/badges/chip";
import { Button } from "@/components/base/buttons/button";
import { Checkbox } from "@/components/base/checkbox/checkbox";
import { Input } from "@/components/base/input/input";
import { SegmentedControl, SegmentedControlItem } from "@/components/base/segmented-control/segmented-control";
import { Block } from "@/components/tracker/kit";
import { GOOGLE_CLIENT_ID, accessApi, clearToken, saveToken, type Access } from "@/lib/auth";

type GoogleId = { initialize: (o: object) => void; renderButton: (el: HTMLElement, o: object) => void; prompt: () => void; disableAutoSelect: () => void };
const gsi = () => (window as unknown as { google?: { accounts: { id: GoogleId } } }).google?.accounts.id;

/** Google's own sign-in button. `onToken` gets the ID token it returns. */
function GoogleButton({ onToken }: { onToken: () => void }) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const start = () => {
      const g = gsi();
      if (!g || !box.current) return;
      g.initialize({ client_id: GOOGLE_CLIENT_ID, auto_select: true, callback: (r: { credential: string }) => { saveToken(r.credential); onToken(); } });
      g.renderButton(box.current, { theme: "outline", size: "large", text: "signin_with", shape: "pill" });
      g.prompt();
    };
    if (gsi()) { start(); return; }
    const s = document.createElement("script");
    s.src = "https://accounts.google.com/gsi/client"; s.async = true; s.onload = start;
    document.head.appendChild(s);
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
        {access.state === "loading" && <p className="text-body-regular text-text-secondary">Checking your access…</p>}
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

type User = { email: string; role: "admin" | "viewer"; sections: string[] };
type List = { users: User[]; fixed_admins: string[] };

/** Admin only: who can open the tracker, and which sections each viewer sees. */
export function AccessSection({ sections }: { sections: { id: string; label: string }[] }) {
  const [list, setList] = useState<List | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [draft, setDraft] = useState<User>({ email: "", role: "viewer", sections: [] });
  const run = (p: Promise<List>) => p.then((l) => { setList(l); setError(null); }).catch((e: Error) => setError(e.message));
  useEffect(() => { run(accessApi<List>("users")); }, []);
  const save = (u: User) => run(accessApi<List>("users", u));

  const row = (u: User, onChange: (u: User) => void, action: React.ReactNode) => (
    <div key={u.email || "new"} className="flex flex-col gap-3 border-b border-separator-border p-4 last:border-b-0">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3">
          {action === null ? <span className="text-body-medium text-text-primary">{u.email}</span> : null}
          <SegmentedControl aria-label={`Role for ${u.email || "the new person"}`} selectedKeys={new Set([u.role])}
                            onSelectionChange={(keys) => { const k = [...keys][0]; if (k) onChange({ ...u, role: k as User["role"] }); }}>
            <SegmentedControlItem id="viewer">Viewer</SegmentedControlItem>
            <SegmentedControlItem id="admin">Admin</SegmentedControlItem>
          </SegmentedControl>
        </div>
        {action}
      </div>
      {u.role === "admin"
        ? <p className="text-body-regular text-text-tertiary">An admin sees every section and can edit this list.</p>
        : <div className="flex flex-wrap gap-x-5 gap-y-2">
            {sections.map((s) => (
              <Checkbox key={s.id} isSelected={u.sections.includes(s.id)}
                        onChange={(on) => onChange({ ...u, sections: on ? [...u.sections, s.id] : u.sections.filter((x) => x !== s.id) })}>
                {s.label}
              </Checkbox>
            ))}
          </div>}
    </div>
  );

  return (
    <>
      {error && <p role="alert" className="text-body-regular text-text-error-primary">{error}</p>}
      <Block title="Add a person" note="They sign in with this Google account. Saving an email that is already listed replaces what it sees.">
        <div className="rounded-2xl border border-border-table">
          {row(draft, setDraft, (
            <div className="flex flex-wrap items-end gap-2">
              <Input aria-label="Email" type="email" placeholder="name@company.com" value={draft.email} onChange={(v) => setDraft({ ...draft, email: v })} />
              <Button size="small" disabled={!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(draft.email.trim())}
                      onClick={() => { save({ ...draft, email: draft.email.trim() }); setDraft({ email: "", role: "viewer", sections: [] }); }}>Add</Button>
            </div>
          ))}
        </div>
      </Block>
      <Block title="People with access" note={list ? `${list.users.length + list.fixed_admins.length} in all · a change is saved as you make it` : "Loading…"}>
        <div className="rounded-2xl border border-border-table">
          {(list?.fixed_admins ?? []).map((e) => (
            <div key={e} className="flex flex-wrap items-center gap-3 border-b border-separator-border p-4 last:border-b-0">
              <span className="text-body-medium text-text-primary">{e}</span>
              <Chip variant="subtle" color="blue">Admin · set on the server</Chip>
            </div>
          ))}
          {(list?.users ?? []).map((u) => (
            <div key={u.email}>
              {row(u, save, null)}
              <div className="-mt-px flex justify-end border-b border-separator-border px-4 pb-3">
                <Button variant="ghost" size="small" onClick={() => run(accessApi<List>("users/remove", { email: u.email }))}>Remove {u.email}</Button>
              </div>
            </div>
          ))}
          {list && list.users.length + list.fixed_admins.length === 0 && <p className="p-4 text-body-regular text-text-tertiary">Nobody yet.</p>}
        </div>
      </Block>
    </>
  );
}
