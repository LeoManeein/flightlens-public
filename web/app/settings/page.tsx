"use client";
import { useEffect, useRef, useState } from "react";
import { Button, Card, Field, inputCls } from "@/components/ui";
import { WorkCalendarCard } from "@/components/work-calendar";
import { api, ApiError, Trip } from "@/lib/api";

type Defaults = { home_airport: string | null; quote_seller: string | null; prefs: Trip["prefs"]; monitor: Trip["monitor"] };

export default function SettingsPage() {
  return (
    <div className="space-y-5">
      <h1 className="text-2xl font-semibold">Settings</h1>
      <AlertsCard />
      <DefaultsCard />
      <WorkCalendarCard />
      <BudgetCard />
      <BackupCard />
    </div>
  );
}

function DefaultsCard() {
  const [d, setD] = useState<Defaults | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  useEffect(() => { api<{ defaults: Defaults }>("/api/settings/defaults").then((r) => setD(r.defaults)); }, []);
  if (!d) return null;
  const num = (v: string) => (v === "" ? null : Number(v));
  const save = () => api("/api/settings/defaults", { method: "PUT", body: JSON.stringify(d) })
    .then(() => setMsg("saved")).catch((e) => setMsg(e instanceof ApiError ? e.message : String(e)));
  return (
    <Card title="Defaults for new trips & quotes">
      <div className="grid gap-3 sm:grid-cols-3">
        <Field label="Home airport" hint="pre-fills “From” on new trips">
          <input className={inputCls} maxLength={3} value={d.home_airport ?? ""} onChange={(e) => setD({ ...d, home_airport: e.target.value.toUpperCase() || null })} />
        </Field>
        <Field label="Usual quote seller" hint="pre-fills “Prices you saw yourself”, e.g. your card’s travel portal">
          <input className={inputCls} value={d.quote_seller ?? ""} onChange={(e) => setD({ ...d, quote_seller: e.target.value || null })} />
        </Field>
        <Field label="Min hours at destination" hint="blank = none">
          <input type="number" className={inputCls} value={d.prefs.min_hours_at_destination ?? ""}
            onChange={(e) => setD({ ...d, prefs: { ...d.prefs, min_hours_at_destination: num(e.target.value) } })} />
        </Field>
        <Field label="Cost of one PTO day ($)">
          <input type="number" className={inputCls} value={d.prefs.pto_day_cost} onChange={(e) => setD({ ...d, prefs: { ...d.prefs, pto_day_cost: Number(e.target.value) } })} />
        </Field>
        <Field label="Value of an extra day there ($)">
          <input type="number" className={inputCls} value={d.prefs.extra_day_value} onChange={(e) => setD({ ...d, prefs: { ...d.prefs, extra_day_value: Number(e.target.value) } })} />
        </Field>
        <Field label="Max stops each way">
          <select className={inputCls} value={d.prefs.max_stops} onChange={(e) => setD({ ...d, prefs: { ...d.prefs, max_stops: Number(e.target.value) } })}>
            <option value={0}>Nonstop only</option><option value={1}>1 stop</option><option value={2}>2 stops</option>
          </select>
        </Field>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={d.prefs.carry_on_required} onChange={(e) => setD({ ...d, prefs: { ...d.prefs, carry_on_required: e.target.checked } })} />
          Carry-on required
        </label>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={d.monitor.enabled} onChange={(e) => setD({ ...d, monitor: { ...d.monitor, enabled: e.target.checked } })} />
          Track new trips daily at {d.monitor.times.join(", ")}
        </label>
      </div>
      <div className="mt-3 flex items-center gap-3"><Button onClick={save}>Save defaults</Button>{msg && <span className="text-xs text-slate-500">{msg}</span>}</div>
    </Card>
  );
}

function AlertsCard() {
  const [configured, setConfigured] = useState<boolean | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  useEffect(() => { api<{ webhook_configured: boolean }>("/api/alerts").then((r) => setConfigured(r.webhook_configured)); }, []);
  const test = () => api("/api/alerts/test", { method: "POST" })
    .then(() => setMsg("sent — check your Discord channel")).catch((e) => setMsg(e instanceof ApiError ? e.message : String(e)));
  return (
    <Card title="Alerts (Discord)">
      <p className="text-sm text-slate-600 dark:text-slate-300">
        {configured == null ? "…" : configured ? "Webhook configured." : "No webhook yet — alerts are off."} Alerts fire when an airline-direct
        price beats your price to beat (again only after a further drop), when a watched flight drops, and once a day if searches fail.
      </p>
      <div className="mt-3 flex items-center gap-3">
        <Button disabled={!configured} onClick={test}>Send test alert</Button>
        {msg && <span className="text-xs text-slate-500">{msg}</span>}
      </div>
      {configured === false && (
        <p className="mt-2 text-xs text-slate-500">
          Discord: channel settings → Integrations → Webhooks → New Webhook → Copy Webhook URL, then in the repo run
          <code className="mx-1">scripts/set_secret.sh DISCORD_WEBHOOK_URL</code> and redeploy (or put it in <code>.env</code> locally).
        </p>
      )}
    </Card>
  );
}

function BudgetCard() {
  const [s, setS] = useState<{ monthly_cap: number; reserve: number } | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  useEffect(() => { api<{ settings: { monthly_cap: number; reserve: number } }>("/api/budget").then((b) => setS(b.settings)); }, []);
  if (!s) return null;
  return (
    <Card title="SerpApi budget">
      <div className="grid gap-3 sm:grid-cols-3">
        <Field label="Monthly cap" hint="SerpApi free plan = 250"><input type="number" className={inputCls} value={s.monthly_cap} onChange={(e) => setS({ ...s, monthly_cap: Number(e.target.value) })} /></Field>
        <Field label="Reserve for manual checks" hint="scheduled runs never spend this"><input type="number" className={inputCls} value={s.reserve} onChange={(e) => setS({ ...s, reserve: Number(e.target.value) })} /></Field>
      </div>
      <div className="mt-3 flex items-center gap-3">
        <Button onClick={() => api("/api/settings/budget", { method: "PUT", body: JSON.stringify(s) }).then(() => setMsg("saved"))}>Save budget</Button>
        {msg && <span className="text-xs text-slate-500">{msg}</span>}
      </div>
    </Card>
  );
}

function BackupCard() {
  const file = useRef<HTMLInputElement>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const download = async () => {
    const bundle = await api<object>("/api/export");
    const url = URL.createObjectURL(new Blob([JSON.stringify(bundle, null, 2)], { type: "application/json" }));
    const a = Object.assign(document.createElement("a"), { href: url, download: `flightlens-export-${new Date().toISOString().slice(0, 10)}.json` });
    a.click();
    URL.revokeObjectURL(url);
  };
  const upload = async (f: File) => {
    try {
      const r = await api<{ trips: number; settings: number }>("/api/import", { method: "POST", body: await f.text() });
      setMsg(`imported ${r.trips} trip(s) and ${r.settings} setting(s)`);
    } catch (e) { setMsg(e instanceof ApiError ? e.message : String(e)); }
  };
  return (
    <Card title="Backup & move">
      <p className="mb-3 text-sm text-slate-600 dark:text-slate-300">
        Trips and settings live in the database, not in code. Export them as a backup or to move to a server; importing updates trips with the same name.
        The file holds your travel plans — keep it private.
      </p>
      <div className="flex flex-wrap gap-2">
        <Button onClick={download}>Export trips & settings</Button>
        <Button variant="secondary" onClick={() => file.current?.click()}>Import…</Button>
        <input ref={file} type="file" accept=".json,application/json" className="hidden" onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} />
      </div>
      {msg && <p className="mt-2 text-xs text-slate-500">{msg}</p>}
    </Card>
  );
}
