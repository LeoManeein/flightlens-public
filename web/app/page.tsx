"use client";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { BudgetMeter } from "@/components/budget";
import { Badge, Button, Card, JobBanner, Status, useJob } from "@/components/ui";
import { api, Budget, Job, TripSummary } from "@/lib/api";
import { ago, money, when } from "@/lib/format";

export default function Overview() {
  const [trips, setTrips] = useState<TripSummary[] | null>(null);
  const [budget, setBudget] = useState<Budget | null>(null);
  const [jobs, setJobs] = useState<{ runs: Job[]; upcoming: { id: string; trip: string; next_run: string | null }[] } | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const load = useCallback(() => {
    Promise.all([api<TripSummary[]>("/api/trips"), api<Budget>("/api/budget"), api<typeof jobs>("/api/jobs?limit=8")])
      .then(([t, b, j]) => { setTrips(t); setBudget(b); setJobs(j); setErr(null); })
      .catch((e) => setErr(String(e)));
  }, []);
  useEffect(load, [load]);
  const { job, error, run, busy } = useJob(load);

  if (err) return <p className="text-rose-600">Can’t reach the FlightLens API: {err}. Is <code>flightlens serve</code> running?</p>;
  if (!trips) return <p className="text-slate-500">Loading…</p>;

  return (
    <div className="space-y-6">
      <JobBanner job={job} error={error} />
      <div className="grid gap-4 md:grid-cols-2">
        {trips.map((t) => {
          const target = t.trip.target_price;
          const best = t.best_verified_price ?? t.best_price;
          const next = jobs?.upcoming.find((u) => u.trip === t.trip.name);
          return (
            <Card key={t.trip.name}
              title={<Link href={`/trip?name=${encodeURIComponent(t.trip.name)}`} className="hover:text-sky-600">{t.trip.name}</Link>}
              actions={t.trip.monitor.enabled ? <Badge tone="blue">tracking {t.trip.monitor.times.join(", ")}</Badge> : <Badge>not tracked</Badge>}>
              <Link href={`/trip?name=${encodeURIComponent(t.trip.name)}`} className="block">
                <div className="text-2xl font-semibold">{t.trip.origin} ⇄ {t.trip.destination}</div>
                <div className="mt-3 grid grid-cols-3 gap-3 text-sm">
                  <Stat label="Airline-direct" value={money(t.best_verified_price)} tone={t.best_verified_price != null ? "text-emerald-600" : ""} />
                  <Stat label="Search best" value={money(t.best_price)} hint="seller unverified" />
                  {t.price_to_beat
                    ? <Stat label="To beat" value={money(t.price_to_beat.price)} hint={t.price_to_beat.seller} />
                    : <Stat label="Target" value={money(target)}
                        hint={target != null && best != null ? (best <= target ? "met ✓" : `${money(best - target)} over`) : undefined} />}
                </div>
              </Link>
              <div className="mt-4 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500">
                <span>
                  searched {ago(t.last_search)}
                  {t.last_job && <> · last job <Status value={t.last_job.status} /></>}
                  {next?.next_run && <> · next {when(next.next_run)}</>}
                </span>
                <div className="flex gap-2">
                  <Button variant="secondary" disabled={busy} onClick={() => run(t.trip.name, "search")} title="Free (Google Flights via Fli)">Search</Button>
                  <Button disabled={busy || !budget?.key_configured} onClick={() => run(t.trip.name, "track")}
                    title="Search, then seller-check the cheapest options (uses SerpApi)">Search + check sellers</Button>
                </div>
              </div>
            </Card>
          );
        })}
        <Link href="/edit" className="flex min-h-40 items-center justify-center rounded-xl border-2 border-dashed border-slate-300 text-slate-500 hover:border-sky-500 hover:text-sky-600 dark:border-slate-700">
          + Add a trip
        </Link>
      </div>

      <div className="grid gap-4 md:grid-cols-3">
        {budget && (
          <Card title="SerpApi budget" actions={<Link href="/monitor" className="text-sm text-sky-600">details →</Link>}>
            <BudgetMeter b={budget} />
          </Card>
        )}
        <Card title="Recent jobs" className="md:col-span-2" actions={<Link href="/monitor" className="text-sm text-sky-600">all →</Link>}>
          <ul className="divide-y divide-slate-100 text-sm dark:divide-slate-800">
            {jobs?.runs.length ? jobs.runs.map((j) => (
              <li key={j.id} className="flex flex-wrap items-baseline gap-2 py-1.5">
                <Status value={j.status} />
                <span className="font-medium">{j.trip}</span>
                <span className="text-slate-500">{j.job} · {j.trigger} · {when(j.started_at)}</span>
                <span className="w-full truncate text-slate-600 dark:text-slate-400" title={j.detail ?? ""}>{j.detail}</span>
              </li>
            )) : <li className="py-2 text-slate-500">No jobs yet.</li>}
          </ul>
        </Card>
      </div>
    </div>
  );
}

function Stat({ label, value, hint, tone = "" }: { label: string; value: string; hint?: string; tone?: string }) {
  return (
    <div>
      <div className="text-xs text-slate-500">{label}</div>
      <div className={`num text-lg font-semibold ${tone}`}>{value}</div>
      {hint && <div className="text-xs text-slate-500">{hint}</div>}
    </div>
  );
}
