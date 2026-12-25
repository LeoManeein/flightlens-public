"use client";
import { useCallback, useEffect, useState } from "react";
import { Button, Field, Technical } from "@/components/kit";
import { api, ApiError, Backup, Person, problems } from "@/lib/api";
import { ago, monthDay, plural } from "@/lib/format";

const HEALTH = { ok: "Last searches worked", partial: "Some searches failed", failed: "Last search failed" };
const failing = (p: Person) => p.status === "failed" || p.status === "partial";

/** Who the owner has invited, and whether their searches work. Nothing about their trips is shown. The server refuses
 *  this data to anyone else, whatever this page shows. */
export default function AdminPage() {
  const [people, setPeople] = useState<Person[] | null>(null);
  const [backup, setBackup] = useState<Backup | "unknown" | null>(null);
  const [refused, setRefused] = useState(false);
  const [email, setEmail] = useState("");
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
    if (await send({ method: "POST", body: JSON.stringify({ email }) })) setEmail("");
  };

  if (refused) return <div className="page"><h1>Admin</h1><p className="mt-4 text-muted">Only the owner can open this page.</p></div>;
  if (!people) return <div className="page"><h1>Admin</h1>{error
    ? <div role="alert" className="warn mt-4 flex flex-wrap items-center justify-between gap-3"><p className="font-medium">{error}</p><Button onClick={() => send()}>Try again</Button></div>
    : <p className="mt-4 text-muted">Loading…</p>}</div>;

  const bad = people.filter(failing).length;
  return (
    <div className="page">
      <div className="flex flex-wrap items-center justify-between gap-3"><h1>Admin</h1><Button disabled={busy} onClick={() => send()}>Refresh</Button></div>
      <p className="text-muted">Friends you’ve invited and whether their searches work. Their trips stay private to them.</p>
      <h2 className="mt-7">{people.length ? `${plural(people.length, "friend")}, ${bad ? `${bad} with failed searches` : "no failed searches"}` : "No friends yet"}</h2>
      <ul className="mt-3">{[...people].sort((a, b) => Number(failing(b)) - Number(failing(a))).map((p) => (
        <li key={p.id} className="border-t border-line py-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <b className="break-all font-medium">{p.email}</b>
            {removing === p.id
              ? <span className="flex gap-2"><Button disabled={busy} onClick={() => setRemoving(null)}>Keep</Button><Button kind="ink" disabled={busy} onClick={() => send({ method: "DELETE" }, `/${p.id}`)}>Remove</Button></span>
              : <Button aria-label={`Remove ${p.email}`} onClick={() => setRemoving(p.id)}>Remove…</Button>}
          </div>
          {removing === p.id && <p role="status" className="mt-1 text-sm">They’ll lose access and their daily searches stop. Their SerpApi key is deleted (encrypted backups keep a copy for up to 60 days). Their trips are kept in case you add them again. Take their email out of the rule in Cloudflare too.</p>}
          {!p.signed_in_at && removing !== p.id && <CloudflareStep email={p.email} />}
          <p className={`mt-1 ${failing(p) ? "font-medium" : "text-muted"}`}>{p.status ? HEALTH[p.status] : "No searches yet"}{p.last_run && `, ${ago(p.last_run)}`}</p>
          <p className="mt-1 text-sm text-muted">{!p.has_key && "No SerpApi key yet. "}{p.paid_used != null && `${p.paid_used} of ${p.paid_cap} paid checks used this month. `}Added {monthDay(p.invited_at)}.</p>
          <Technical className="mt-1.5" lines={p.errors} />
        </li>
      ))}</ul>
      <h2 className="mt-7">Add a friend</h2>
      <form onSubmit={add} className="mt-3 flex flex-wrap items-end gap-2">
        <Field label="Friend’s email"><input type="email" required className="input" value={email} onChange={(e) => setEmail(e.target.value)} /></Field>
        <Button type="submit" disabled={busy || !email}>Add</Button>
      </form>
      {error && <p role="alert" className="mt-2 text-sm font-medium">{error}</p>}
      <p className="hint">There’s one more step after this, in Cloudflare. It shows beside their name until they sign in.</p>
      <h2 className="mt-7">Backups</h2>
      {backup && <BackupStatus backup={backup} />}
    </div>
  );
}

/** Cloudflare only emails a code to addresses in its own rule, and says "sent" either way, so a missed step looks like a lost email. */
function CloudflareStep({ email }: { email: string }) {
  const [copied, setCopied] = useState<"yes" | "no" | null>(null);
  const copy = () => navigator.clipboard.writeText(email).then(() => setCopied("yes"), () => setCopied("no"));
  return (
    <div className="warn mt-3">
      <p className="font-medium">Hasn’t signed in yet. Have you added them in Cloudflare?</p>
      <p className="mt-1 text-sm">They won’t get a sign-in code until this email is there too. In Cloudflare, open Zero Trust, Access controls, Applications, then this app. Add the email to its rule for friends, and save.</p>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <Button aria-label={`Copy ${email}`} onClick={copy}>Copy email</Button>
        <a className="btn" href="https://dash.cloudflare.com/" target="_blank" rel="noreferrer">Open Cloudflare<span className="sr-only"> (opens a new tab)</span></a>
        <span role="status" className="text-sm">{copied === "yes" && "Copied."}{copied === "no" && "Couldn’t copy. Select the email above instead."}</span>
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
    <p className="mt-1 text-sm text-muted">Everyone’s data is encrypted and stored off the server every night.{backup.stored_bytes != null && ` ${(backup.stored_bytes / 1e6).toFixed(1)} MB stored.`}</p>
    <Technical className="mt-1.5" lines={backup.problem ? [backup.problem] : []} />
  </>;
}
