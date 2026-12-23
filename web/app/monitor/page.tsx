"use client";
import { useCallback, useEffect, useState } from "react";
import { BudgetMeter } from "@/components/budget";
import { Button, Card, Status } from "@/components/ui";
import { api, Budget, Job, SentAlert } from "@/lib/api";
import { when } from "@/lib/format";

type Jobs = { runs: Job[]; upcoming: { id: string; trip: string; next_run: string | null }[] };
type Provider = { plan_name: string; searches_per_month: number; plan_searches_left: number; this_month_usage: number };

export default function Monitor() {
  const [jobs, setJobs] = useState<Jobs | null>(null);
  const [budget, setBudget] = useState<Budget | null>(null);
  const [provider, setProvider] = useState<Provider | string | null>(null);
  const [alerts, setAlerts] = useState<SentAlert[]>([]);

  const load = useCallback(() => {
    api<Jobs>("/api/jobs?limit=100").then(setJobs);
    api<Budget>("/api/budget").then(setBudget);
    api<{ alerts: SentAlert[] }>("/api/alerts").then((r) => setAlerts(r.alerts));
  }, []);
  useEffect(load, [load]);
  useEffect(() => {
    if (!jobs?.runs.some((j) => j.status === "running")) return;
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, [jobs, load]);

  const reconcile = () =>
    api<Provider>("/api/budget/provider").then((p) => { setProvider(p); load(); }).catch((e) => setProvider(String(e)));

  const maxDaily = Math.max(1, ...(budget?.daily.map((d) => d.calls) ?? [1]));

  return (
    <div className="space-y-5">
      <h1 className="text-2xl font-semibold">Monitor</h1>
      <div className="grid gap-4 md:grid-cols-3">
        <Card title={`SerpApi budget · ${budget?.month ?? ""}`} className="md:col-span-2">
          {budget && <BudgetMeter b={budget} />}
          {budget && (
            <div className="mt-4">
              <div className="mb-1 text-xs text-slate-500">Calls per day (FlightLens ledger)</div>
              <div className="flex h-20 items-end gap-1">
                {budget.daily.length ? budget.daily.map((d) => (
                  <div key={d.day} className="flex-1 rounded-t bg-sky-500" style={{ height: `${(d.calls / maxDaily) * 100}%` }} title={`${d.day}: ${d.calls}`} />
                )) : <p className="text-sm text-slate-500">No calls recorded this month.</p>}
              </div>
              <p className="mt-2 text-xs text-slate-500">
                Ledger: {budget.ledger_used} · SerpApi’s own count: {budget.provider_used ?? "not checked"} — the budget uses the higher.
              </p>
            </div>
          )}
        </Card>
        <Card title="SerpApi">
          <div className="space-y-3 text-sm">
            <Button variant="secondary" onClick={reconcile} title="Free: asks SerpApi for its own count">Check with SerpApi</Button>
            {provider && (typeof provider === "string" ? <p className="text-xs text-rose-600">{provider}</p> : (
              <p className="text-xs text-slate-500">{provider.plan_name}: {provider.this_month_usage} used, {provider.plan_searches_left} left of {provider.searches_per_month}</p>
            ))}
            <p className="text-xs text-slate-500">Cap and reserve: <a className="text-sky-600" href="/settings">Settings</a></p>
          </div>
        </Card>
      </div>

      <Card title="Schedule">
        {jobs?.upcoming.length ? (
          <ul className="text-sm">
            {jobs.upcoming.map((u) => <li key={u.id}><b>{u.trip}</b> — next run {when(u.next_run)}</li>)}
          </ul>
        ) : <p className="text-sm text-slate-500">Nothing scheduled. Turn on “Daily tracking” in a trip, and keep <code>flightlens serve</code> running.</p>}
      </Card>

      <Card title="Alerts sent">
        {alerts.length ? (
          <ul className="space-y-1 text-sm">
            {alerts.map((a) => <li key={a.key}><span className="text-slate-500">{when(a.sent_at)}</span> · {a.title}</li>)}
          </ul>
        ) : <p className="text-sm text-slate-500">No alerts yet.</p>}
      </Card>

      <Card title="Job history" actions={<Button variant="secondary" onClick={load}>Refresh</Button>}>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-left text-xs text-slate-500">
              <tr><th className="py-1">Started</th><th>Trip</th><th>Job</th><th>Trigger</th><th>Status</th><th className="text-right">SerpApi</th><th className="pl-3">Result</th></tr>
            </thead>
            <tbody>
              {jobs?.runs.map((j) => (
                <tr key={j.id} className="border-t border-slate-100 align-top dark:border-slate-800">
                  <td className="whitespace-nowrap py-1.5 pr-2">{when(j.started_at)}</td>
                  <td className="pr-2">{j.trip}</td>
                  <td className="pr-2">{j.job}</td>
                  <td className="pr-2">{j.trigger}</td>
                  <td className="pr-2"><Status value={j.status} /></td>
                  <td className="num text-right">{j.serp_calls}</td>
                  <td className="pl-3 text-slate-600 dark:text-slate-400">{j.detail}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {!jobs?.runs.length && <p className="py-2 text-sm text-slate-500">No jobs yet.</p>}
        </div>
      </Card>
    </div>
  );
}
