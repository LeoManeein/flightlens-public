"use client";
import { useCallback, useEffect, useState } from "react";
import { Button, Field, Technical } from "@/components/kit";
import { api, ApiError, Backup, Person, problems } from "@/lib/api";
import { ago, grouped, pastDay, plural } from "@/lib/format";

const HEALTH = { ok: "Searches work", partial: "Some searches failed", failed: "Last search failed" };
const failing = (p: Person) => p.status === "failed" || p.status === "partial";

/** Who the owner has invited, and whether their searches work. Nothing about their trips is shown. The server refuses
 *  this data to anyone else, whatever this page shows. */
export default function AdminPage() {
  const [people, setPeople] = useState<Person[] | null>(null);
  const [backup, setBackup] = useState<Backup | "unknown" | null>(null);
  const [refused, setRefused] = useState(false);
  const [email, setEmail] = useState("");
  const [adding, setAdding] = useState(false), [find, setFind] = useState("");
  const [added, setAdded] = useState<string | null>(null);  // opens, because it has a step left
  const [removing, setRemoving] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const loadBackup = useCallback(() => { api<Backup>("/api/backup").then(setBackup).catch(() => setBackup("unknown")); }, []);
  const send = useCallback((init?: RequestInit, id = "") => {
    setBusy(true); setError(null); loadBackup();
    return api<Person[]>(`/api/people${id}`, init).then((p) => { setPeople(p); setRemoving(null); return true; })
      .catch((e) => { setRefused(e instanceof ApiError && e.status === 403); setError(problems(e)[0]); return false; }).finally(() => setBusy(false));
  }, [loadBackup]);
  useEffect(() => {
    api<Person[]>("/api/people").then(setPeople).catch((e) => { setRefused(e instanceof ApiError && e.status === 403); setError(problems(e)[0]); });
    loadBackup();
  }, [loadBackup]);
  const add = async (e: React.FormEvent) => {
    e.preventDefault();
    if (await send({ method: "POST", body: JSON.stringify({ email }) })) { setAdded(email.trim().toLowerCase()); setEmail(""); setAdding(false); setFind(""); }
  };

  if (refused) return <div className="page"><h1>Admin</h1><p className="mt-4 text-muted">Only the owner can open this page.</p></div>;
  if (!people) return <div className="page"><h1>Admin</h1>{error
    ? <div role="alert" className="warn mt-4 flex flex-wrap items-center justify-between gap-3"><p className="font-medium">{error}</p><Button onClick={() => send()}>Try again</Button></div>
    : <p className="mt-4 text-muted">Loading…</p>}</div>;

  const bad = people.filter(failing).length, found = people.filter((p) => p.email.includes(find.trim().toLowerCase()));
  const first = (p: Person) => (failing(p) ? 2 : p.signed_in_at ? 0 : 1);
  return (
    <div className="page">
      <div className="flex flex-wrap items-center justify-between gap-3"><h1>Admin</h1><Button disabled={busy} onClick={() => send()}>Refresh</Button></div>
      <p className="text-muted">Friends you’ve invited and whether their searches work. Their trips stay private to them.</p>
      <div className="mt-6 mb-3 flex flex-wrap items-end justify-between gap-3">
        <h2>{people.length ? `${plural(people.length, "friend")}, ${bad ? `${bad} with failed searches` : "no failed searches"}` : "No friends yet"}</h2>
        <div className="flex flex-wrap gap-2">
          {people.length > 7 && <input type="search" className="input !w-48" placeholder="Find a friend" aria-label="Find a friend" value={find} onChange={(e) => setFind(e.target.value)} />}
          <Button aria-expanded={adding} onClick={() => setAdding(!adding)}>Add a friend</Button>
        </div>
      </div>
      {adding && (
        <form onSubmit={add} className="box mb-4">
          <div className="flex flex-wrap items-end gap-2">
            <Field label="Friend’s email"><input type="email" required autoFocus className="input" value={email} onChange={(e) => setEmail(e.target.value)} /></Field>
            <Button type="submit" kind="ink" disabled={busy || !email}>Add</Button>
          </div>
          <p className="hint">There’s one more step after this, in Cloudflare. It shows under their name until they sign in.</p>
        </form>
      )}
      {error && <p role="alert" className="mb-3 text-sm font-medium">{error}</p>}
      {people.length > 0 && <ul className="rows">{found.sort((a, b) => first(b) - first(a) || a.email.localeCompare(b.email)).map((p) => (
        <li key={p.id}><details className="friend" name="friend" open={added === p.email || undefined}>
          <summary>
            <b title={p.email}>{p.email}</b>
            <span className={first(p) ? "font-medium" : "text-muted"}>{p.signed_in_at ? p.status ? HEALTH[p.status] : "No searches yet" : "Hasn’t signed in"}</span>
            <span className="text-sm text-muted">{!p.has_key ? "No key yet" : p.paid_used == null ? "" : `${grouped(p.paid_used)} of ${p.paid_cap == null ? "?" : grouped(p.paid_cap)} paid`}</span>
            <span className="text-sm text-muted">{p.assistant_limit ? `${money(p.assistant_used)} of ${money(p.assistant_limit)} AI` : "AI off"}</span>
          </summary>
          <div>
            {!p.signed_in_at && <CloudflareStep email={p.email} />}
            <p className="text-sm text-muted [overflow-wrap:anywhere]">{p.email}. Added {pastDay(p.invited_at)}.{p.last_run && ` Last searched ${ago(p.last_run)}.`}{!p.has_key && " No SerpApi key yet, so they can’t search."} {p.assistant_limit ? `${p.assistant_used > 0 && p.assistant_used < 0.01 ? "Less than $0.01" : money(p.assistant_used)} of ${money(p.assistant_limit)} of AI help used this month.` : "AI help is off."}</p>
            <AiLimit key={p.assistant_limit} person={p} busy={busy} onSave={(limit) => send({ method: "PUT", body: JSON.stringify({ limit }) }, `/${p.id}/assistant`)}>
              {removing !== p.id && <Button aria-label={`Remove ${p.email}`} onClick={() => setRemoving(p.id)}>Remove…</Button>}
            </AiLimit>
            {removing === p.id && <div className="warn mt-3">
              <p role="status" className="text-sm">They’ll lose access and their automatic searches stop. Their SerpApi key is deleted (encrypted backups keep a copy for up to 60 days). Their trips are kept in case you add them again. Take their email out of the rule in Cloudflare too.</p>
              <span className="mt-3 flex gap-2"><Button disabled={busy} onClick={() => setRemoving(null)}>Keep</Button><Button kind="ink" disabled={busy} onClick={() => send({ method: "DELETE" }, `/${p.id}`)}>Remove</Button></span>
            </div>}
            <Technical className="mt-2" lines={p.errors} />
          </div>
        </details></li>
      ))}</ul>}
      {people.length > 0 && !found.length && <p className="py-4">No friend matches that.</p>}
      {people.length > 0 && <p className="hint">If everyone used all their AI help, it would cost you {money(people.reduce((sum, p) => sum + p.assistant_limit, 0))} a month. You see what they use, never what they write.</p>}
      <h2 className="mt-7">Backups</h2>
      {backup && <BackupStatus backup={backup} />}
    </div>
  );
}

const money = (n: number) => n.toLocaleString("en-US", { style: "currency", currency: "USD" });
const size = (bytes: number) => { const [n, unit] = bytes < 1e9 ? [bytes / 1e6, "MB"] : [bytes / 1e9, "GB"]; return `${n.toLocaleString("en-US", { minimumFractionDigits: 1, maximumFractionDigits: 1 })} ${unit}`; };

/** The trip assistant uses the owner's OpenAI key, so each friend has a monthly limit. */
function AiLimit({ person: p, busy, onSave, children }: { person: Person; busy: boolean; onSave: (limit: number) => void; children: React.ReactNode }) {
  const [text, setText] = useState<string | null>(null);  // null: not being changed
  if (text === null) return <div className="mt-3 flex flex-wrap gap-2"><Button aria-label={`Change the AI limit for ${p.email}`} onClick={() => setText(String(p.assistant_limit))}>Change AI limit</Button>{children}</div>;
  return (
    <form className="mt-2 flex flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); if (Number(text) === p.assistant_limit) setText(null); else onSave(Number(text)); }}>
      <Field label="AI help a month, in dollars (0 turns it off)"><input type="number" required min={0} max={10} step={0.01} autoFocus className="input" value={text} onChange={(e) => setText(e.target.value)} /></Field>
      <Button type="submit" kind="ink" disabled={busy}>Save</Button>
      <Button onClick={() => setText(null)}>Cancel</Button>
    </form>
  );
}

/** Cloudflare only emails a code to addresses in its own rule, and says "sent" either way, so a missed step looks like a lost email. */
function CloudflareStep({ email }: { email: string }) {
  const [copied, setCopied] = useState<"yes" | "no" | null>(null);
  const copy = () => navigator.clipboard.writeText(email).then(() => setCopied("yes"), () => setCopied("no"));
  return (
    <div className="warn mb-3">
      <p className="font-medium">Have you added them in Cloudflare?</p>
      <p className="mt-1 text-sm">They won’t get a sign-in code until this email is there too. In Cloudflare, open Zero Trust, Access controls, Applications, then this app. Add the email to its rule for friends, and save.</p>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <Button aria-label={`Copy ${email}`} onClick={copy}>Copy email</Button>
        <a className="btn" href="https://dash.cloudflare.com/" target="_blank" rel="noreferrer">Open Cloudflare<span className="sr-only"> (opens a new tab)</span></a>
        <span role="status" className="text-sm">{copied === "yes" && "Copied."}{copied === "no" && "Couldn’t copy. Select the email below instead."}</span>
      </div>
    </div>
  );
}

function BackupStatus({ backup }: { backup: Backup | "unknown" }) {
  if (backup === "unknown") return <p className="mt-2 font-medium">Couldn’t check the backups.</p>;
  if (!backup.on) return <p className="mt-2 text-muted">Not set up on this server.</p>;
  const last = backup.last_ok ? `Last complete backup ${ago(backup.last_ok)}` : "No complete backup yet";
  return <>
    <p className={`mt-2 ${backup.problem || backup.overdue ? "font-medium" : "text-muted"}`}>{backup.problem ? "The latest backup had a problem. " : backup.overdue && "Backups are overdue. "}{last}.</p>
    <p className="mt-1 text-sm text-muted">Everyone’s data is encrypted and stored off the server every night.{backup.stored_bytes != null && ` ${size(backup.stored_bytes)} stored.`}</p>
    <Technical className="mt-1.5" lines={backup.problem ? [backup.problem] : []} />
  </>;
}
