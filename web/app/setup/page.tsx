"use client";
import { useState } from "react";
import { Button, Field } from "@/components/kit";
import { api, problems } from "@/lib/api";
import { useMe } from "@/lib/me";

type Plan = { plan_name: string | null; searches_per_month: number | null; plan_searches_left: number | null };
const Out = ({ href, children }: { href: string; children: React.ReactNode }) => <a href={href} target="_blank" rel="noopener noreferrer" className="font-medium underline">{children}</a>;

/** How a friend gets a SerpApi key and saves it here. */
export default function SetupPage() {
  const me = useMe();
  const [key, setKey] = useState("");
  const [plan, setPlan] = useState<Plan | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [deleting, setDeleting] = useState(false);

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true); setError(null);
    try {
      setPlan(await api<Plan>("/api/settings/serpapi-key", { method: "PUT", body: JSON.stringify({ key }) }));
      setKey("");
    } catch (err) { setError(problems(err)[0]); }
    setBusy(false);
  };
  const remove = async () => {
    setBusy(true); setError(null);
    try { await api("/api/settings/serpapi-key", { method: "DELETE" }); window.location.assign("/setup"); }
    catch (err) { setError(problems(err)[0]); setBusy(false); }
  };

  if (!me) return <div className="page"><h1>Your SerpApi key</h1><p className="mt-4 text-muted">Loading…</p></div>;
  if (me.role === "owner") return <div className="page"><h1>Your SerpApi key</h1><p className="mt-4 text-muted">Your key is set on the server. Friends add theirs on this page.</p></div>;
  if (plan) return (
    <div className="page">
      <h1>Your key works</h1>
      <p role="status" className="mt-4">{plan.plan_name ? `${plan.plan_name}: ` : ""}{plan.plan_searches_left ?? "unknown"} of {plan.searches_per_month ?? "unknown"} searches left this month.</p>
      <p className="mt-1 text-muted">FlightLens stops at your plan’s monthly limit. You can lower it in Settings, under Paid checks.</p>
      <div className="mt-5 flex flex-wrap gap-2">
        <Button kind="go" onClick={() => window.location.assign(me.has_trips ? "/" : "/edit")}>{me.has_trips ? "See your trips" : "Add your first trip"}</Button>
      </div>
    </div>
  );
  return (
    <div className="page">
      <h1>{me.needs_key ? "Set up flight searches" : "Your SerpApi key"}</h1>
      <p className="text-muted">{me.needs_key ? "FlightLens finds prices through a service called SerpApi. You need your own free key for it before you can add trips." : "A key is saved and was working when you added it. Paste another one to replace it."}</p>
      <ol className="mt-5 grid list-decimal gap-4 pl-5">
        <li><Out href="https://serpapi.com/users/sign_up">Create a SerpApi account</Out> and choose the free plan. It includes 250 searches a month.</li>
        <li>Open <Out href="https://serpapi.com/manage-api-key">your SerpApi key page</Out> and copy the key, a long code of letters and numbers.</li>
        <li>Paste it here. Testing it doesn’t use up a search.
          <form onSubmit={save} className="mt-3 flex flex-wrap items-end gap-2">
            <Field label="SerpApi key"><input type="password" required autoComplete="off" spellCheck={false} className="input" value={key} onChange={(e) => setKey(e.target.value)} /></Field>
            <Button kind="go" type="submit" disabled={busy || !key.trim()}>{busy ? "Testing…" : "Test and save"}</Button>
          </form>
          {error && <p role="alert" className="mt-2 text-sm font-medium">{error}</p>}
        </li>
      </ol>
      <h2 className="mt-8">What happens to your key</h2>
      <p className="mt-1 text-muted">It’s stored encrypted, used only for your own searches, and never shown again, not even to you. The person who runs FlightLens doesn’t see it in the app, but could technically get to it on the server. You can delete it here, or make a new one at SerpApi, whenever you like.</p>
      {!me.needs_key && <div className="mt-4 flex flex-wrap items-center gap-2">{deleting
        ? <><span className="text-sm">Your searches will stop. Your trips stay. Encrypted backups keep a copy of the key for up to 60 days.</span><Button disabled={busy} onClick={() => setDeleting(false)}>Keep</Button><Button kind="ink" disabled={busy} onClick={remove}>Delete key</Button></>
        : <Button onClick={() => setDeleting(true)}>Delete key…</Button>}</div>}
    </div>
  );
}
