"use client";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";
import { Button, Card, Field, inputCls } from "@/components/ui";
import { api, ApiError, LegPrefs, Trip, Window } from "@/lib/api";

const DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];

const blank = (): Trip => ({
  name: "", origin: "", destination: "", outbound_dates: [], inbound_dates: [], target_price: null, reference_observations: [], watch: [],
  dates: { start: null, end: null, patterns: [{ depart: "fri", return: "sun" }], pairs: [], exclude_dates: [], extend_through_holidays: true },
  outbound: { depart_between: null, arrive_between: null, arrive_same_day: false },
  return: { depart_between: null, arrive_between: null, arrive_same_day: false },
  prefs: { max_stops: 1, max_duration_hours: null, carry_on_required: true, exclude_carriers: [],
    min_hours_at_destination: 48, pto_day_cost: 150, extra_day_value: 100 },
  monitor: { enabled: false, times: ["07:00"], verify_top: 3, max_calls_per_run: 12,
    recheck_after_days: 3, recheck_price_move: 10, alerts: true, alert_min_drop: 15 },
});

const t5 = (s: string | null | undefined) => (s ? s.slice(0, 5) : "");
const list = (s: string) => s.split(",").map((x) => x.trim()).filter(Boolean);

export default function TripEditor() {
  const name = useSearchParams().get("name");
  const router = useRouter();
  const [trip, setTrip] = useState<Trip | null>(name ? null : blank());
  const [newName, setNewName] = useState(name ?? "");
  const [errors, setErrors] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const usesPairs = (trip?.dates.pairs.length ?? 0) > 0 && !(trip?.dates.patterns.length);
  const [mode, setMode] = useState<"patterns" | "pairs">("patterns");

  useEffect(() => {
    if (!name) api<{ new_trip: Trip }>("/api/settings/defaults").then((r) => setTrip(r.new_trip)).catch(() => {});
    if (name) api<Trip>(`/api/trips/${encodeURIComponent(name)}`).then((t) => {
      setTrip(t);
      setMode(t.dates.pairs.length && !t.dates.patterns.length ? "pairs" : "patterns");
    }).catch((e) => setErrors([String(e)]));
  }, [name]);

  if (!trip) return <p className="text-slate-500">{errors[0] ?? "Loading…"}</p>;
  const set = (patch: Partial<Trip>) => setTrip({ ...trip, ...patch });
  const setDates = (patch: Partial<Trip["dates"]>) => set({ dates: { ...trip.dates, ...patch } });

  const save = async () => {
    setSaving(true); setErrors([]);
    const target = (newName || trip.name).trim().toLowerCase().replace(/\s+/g, "-");
    const body: Trip = {
      ...trip,
      name: target,
      outbound_dates: (trip.outbound_dates ?? []).filter(Boolean),
      inbound_dates: (trip.inbound_dates ?? []).filter(Boolean),
      origin: trip.origin.toUpperCase(), destination: trip.destination.toUpperCase(),
      dates: mode === "patterns" ? { ...trip.dates, pairs: [] } : { ...trip.dates, patterns: [], start: null, end: null },
    };
    try {
      if (name && target !== name) {  // rename first: carries runs, checks, jobs and quotes over
        await api(`/api/trips/${encodeURIComponent(name)}/rename`, { method: "POST", body: JSON.stringify({ name: target }) });
      }
      await api(`/api/trips/${encodeURIComponent(target)}`, { method: "PUT", body: JSON.stringify(body) });
      router.push(`/trip?name=${encodeURIComponent(target)}`);
    } catch (e) {
      if (e instanceof ApiError && Array.isArray((e.body as { detail?: unknown })?.detail)) {
        setErrors(((e.body as { detail: { loc: string[]; msg: string }[] }).detail).map((d) => `${d.loc.join(" → ")}: ${d.msg}`));
      } else setErrors([String(e)]);
    } finally { setSaving(false); }
  };

  const remove = async () => {
    if (!confirm(`Delete trip ${trip.name}? Search history stays in the database.`)) return;
    await api(`/api/trips/${encodeURIComponent(trip.name)}`, { method: "DELETE" });
    router.push("/");
  };

  return (
    <div className="space-y-4">
      <h1 className="text-2xl font-semibold">{name ? `Edit ${name}` : "New trip"}</h1>

      <Card title="Trip">
        <div className="grid gap-3 sm:grid-cols-4">
          <Field label="Name" hint={name ? "renaming keeps this trip’s history" : "e.g. spring-break"}>
            <input className={inputCls} value={newName} onChange={(e) => setNewName(e.target.value.toLowerCase().replace(/\s+/g, "-"))} />
          </Field>
          <Field label="From (IATA)"><input className={inputCls} maxLength={3} value={trip.origin} onChange={(e) => set({ origin: e.target.value })} /></Field>
          <Field label="To (IATA)"><input className={inputCls} maxLength={3} value={trip.destination} onChange={(e) => set({ destination: e.target.value })} /></Field>
          <Field label="Target round-trip price (USD)">
            <input type="number" className={inputCls} value={trip.target_price ?? ""} onChange={(e) => set({ target_price: e.target.value ? Number(e.target.value) : null })} />
          </Field>
        </div>
      </Card>

      <Card title="Outbound-only tracking">
        <p className="mb-2 text-sm text-slate-500">Track these departure dates separately when you have another return option. Round-trip searches remain unchanged.</p>
        {(trip.outbound_dates ?? []).map((d, i) => (
          <div className="mb-2 flex gap-2" key={i}>
            <input type="date" className={inputCls} value={d} onChange={(e) => set({ outbound_dates: trip.outbound_dates.map((x, j) => j === i ? e.target.value : x) })} />
            <Button variant="secondary" onClick={() => set({ outbound_dates: trip.outbound_dates.filter((_, j) => j !== i) })}>Remove</Button>
          </div>
        ))}
        <Button variant="secondary" onClick={() => set({ outbound_dates: [...(trip.outbound_dates ?? []), ""] })}>+ Add outbound date</Button>
      </Card>

      <Card title="Inbound-only tracking">
        <p className="mb-2 text-sm text-slate-500">Track return flights separately from round trips.</p>
        {(trip.inbound_dates ?? []).map((d, i) => (
          <div className="mb-2 flex gap-2" key={i}>
            <input type="date" className={inputCls} value={d} onChange={(e) => set({ inbound_dates: trip.inbound_dates.map((x, j) => j === i ? e.target.value : x) })} />
            <Button variant="secondary" onClick={() => set({ inbound_dates: trip.inbound_dates.filter((_, j) => j !== i) })}>Remove</Button>
          </div>
        ))}
        <Button variant="secondary" onClick={() => set({ inbound_dates: [...(trip.inbound_dates ?? []), ""] })}>+ Add inbound date</Button>
      </Card>

      <Card title="Dates">
        <div className="mb-3 flex gap-4 text-sm">
          <label className="flex items-center gap-1.5"><input type="radio" checked={mode === "patterns"} onChange={() => setMode("patterns")} /> Repeating weekdays in a range</label>
          <label className="flex items-center gap-1.5"><input type="radio" checked={mode === "pairs"} onChange={() => setMode("pairs")} /> Specific date pairs</label>
        </div>
        {mode === "patterns" ? (
          <div className="space-y-3">
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="First departure date"><input type="date" className={inputCls} value={trip.dates.start ?? ""} onChange={(e) => setDates({ start: e.target.value || null })} /></Field>
              <Field label="Last departure date"><input type="date" className={inputCls} value={trip.dates.end ?? ""} onChange={(e) => setDates({ end: e.target.value || null })} /></Field>
            </div>
            {trip.dates.patterns.map((p, i) => (
              <div key={i} className="flex items-end gap-2">
                <Field label="Depart on"><DaySelect value={p.depart} onChange={(v) => setDates({ patterns: trip.dates.patterns.map((x, j) => j === i ? { ...x, depart: v } : x) })} /></Field>
                <Field label="Return on"><DaySelect value={p.return} onChange={(v) => setDates({ patterns: trip.dates.patterns.map((x, j) => j === i ? { ...x, return: v } : x) })} /></Field>
                <Button variant="secondary" onClick={() => setDates({ patterns: trip.dates.patterns.filter((_, j) => j !== i) })}>Remove</Button>
              </div>
            ))}
            <Button variant="secondary" onClick={() => setDates({ patterns: [...trip.dates.patterns, { depart: "fri", return: "mon" }] })}>+ Add pattern</Button>
          </div>
        ) : (
          <div className="space-y-2">
            {trip.dates.pairs.map((p, i) => (
              <div key={i} className="flex items-end gap-2">
                <Field label="Depart"><input type="date" className={inputCls} value={p[0]} onChange={(e) => setDates({ pairs: trip.dates.pairs.map((x, j) => j === i ? [e.target.value, x[1]] : x) })} /></Field>
                <Field label="Return"><input type="date" className={inputCls} value={p[1]} onChange={(e) => setDates({ pairs: trip.dates.pairs.map((x, j) => j === i ? [x[0], e.target.value] : x) })} /></Field>
                <Button variant="secondary" onClick={() => setDates({ pairs: trip.dates.pairs.filter((_, j) => j !== i) })}>Remove</Button>
              </div>
            ))}
            <Button variant="secondary" onClick={() => setDates({ pairs: [...trip.dates.pairs, ["", ""]] })}>+ Add date pair</Button>
          </div>
        )}
        <label className="mt-3 flex items-center gap-2 text-sm">
          <input type="checkbox" checked={trip.dates.extend_through_holidays} onChange={(e) => setDates({ extend_through_holidays: e.target.checked })} />
          Holiday-aware: when a return day runs into a holiday (e.g. Sun → MLK Monday), also search returning on the holiday
        </label>
        <div className="mt-3">
          <Field label="Skip these dates" hint="comma-separated dates, YYYY-MM-DD">
            <input className={inputCls} value={trip.dates.exclude_dates.join(", ")} onChange={(e) => setDates({ exclude_dates: list(e.target.value) })} />
          </Field>
        </div>
        {usesPairs && mode === "patterns" && <p className="mt-2 text-xs text-amber-600">Saving in this mode drops the specific date pairs.</p>}
      </Card>

      <div className="grid gap-4 md:grid-cols-2">
        <LegCard title={`Outbound ${trip.origin} → ${trip.destination || "?"}`} leg={trip.outbound} onChange={(l) => set({ outbound: l })} />
        <LegCard title={`Return ${trip.destination || "?"} → ${trip.origin}`} leg={trip.return} onChange={(l) => set({ return: l })} />
      </div>

      <Card title="Rules (hard filters)">
        <div className="grid gap-3 sm:grid-cols-4">
          <Field label="Max stops each way">
            <select className={inputCls} value={trip.prefs.max_stops} onChange={(e) => set({ prefs: { ...trip.prefs, max_stops: Number(e.target.value) } })}>
              <option value={0}>Nonstop only</option><option value={1}>1 stop</option><option value={2}>2 stops</option>
            </select>
          </Field>
          <Field label="Max hours each way" hint="blank = no limit">
            <input type="number" step="0.5" className={inputCls} value={trip.prefs.max_duration_hours ?? ""}
              onChange={(e) => set({ prefs: { ...trip.prefs, max_duration_hours: e.target.value ? Number(e.target.value) : null } })} />
          </Field>
          <Field label="Min time at destination (hours)" hint="landing → leaving; blank = no minimum">
            <input type="number" step="1" className={inputCls} value={trip.prefs.min_hours_at_destination ?? ""}
              onChange={(e) => set({ prefs: { ...trip.prefs, min_hours_at_destination: e.target.value ? Number(e.target.value) : null } })} />
          </Field>
          <Field label="Exclude airlines" hint="IATA codes, e.g. NK, F9">
            <input className={inputCls} value={trip.prefs.exclude_carriers.join(", ")}
              onChange={(e) => set({ prefs: { ...trip.prefs, exclude_carriers: list(e.target.value.toUpperCase()) } })} />
          </Field>
          <label className="mt-6 flex items-center gap-2 text-sm">
            <input type="checkbox" checked={trip.prefs.carry_on_required} onChange={(e) => set({ prefs: { ...trip.prefs, carry_on_required: e.target.checked } })} />
            Full-size carry-on required
          </label>
        </div>
      </Card>

      <Card title="Ranking: what your time is worth">
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Cost of one PTO day ($)" hint="Workdays you’d take off (weekends and holidays are free)">
            <input type="number" className={inputCls} value={trip.prefs.pto_day_cost}
              onChange={(e) => set({ prefs: { ...trip.prefs, pto_day_cost: Number(e.target.value) } })} />
          </Field>
          <Field label="Value of an extra day at the destination ($)" hint="How much more you’d pay for 24 h more there">
            <input type="number" className={inputCls} value={trip.prefs.extra_day_value}
              onChange={(e) => set({ prefs: { ...trip.prefs, extra_day_value: Number(e.target.value) } })} />
          </Field>
        </div>
        <p className="mt-2 text-xs text-slate-500">
          Options are ranked by value = price + PTO days × {trip.prefs.pto_day_cost ? `$${trip.prefs.pto_day_cost}` : "$0"} − days there × {`$${trip.prefs.extra_day_value}`}.
          Example: returning on MLK Monday instead of Sunday wins unless Sunday is more than ${trip.prefs.extra_day_value} cheaper.
        </p>
      </Card>

      <Card title="Daily tracking">
        <div className="grid gap-3 sm:grid-cols-4">
          <label className="mt-6 flex items-center gap-2 text-sm">
            <input type="checkbox" checked={trip.monitor.enabled} onChange={(e) => set({ monitor: { ...trip.monitor, enabled: e.target.checked } })} />
            Track this trip automatically
          </label>
          <Field label="Run at (local time)" hint="comma-separated, e.g. 07:00, 19:00">
            <input className={inputCls} value={trip.monitor.times.join(", ")} onChange={(e) => set({ monitor: { ...trip.monitor, times: list(e.target.value) } })} />
          </Field>
          <Field label="Seller-check top N" hint="0 = search only (free)">
            <input type="number" min={0} max={10} className={inputCls} value={trip.monitor.verify_top}
              onChange={(e) => set({ monitor: { ...trip.monitor, verify_top: Number(e.target.value) } })} />
          </Field>
          <Field label="Max SerpApi calls per run" hint="the monthly allowance may lower this">
            <input type="number" min={0} className={inputCls} value={trip.monitor.max_calls_per_run}
              onChange={(e) => set({ monitor: { ...trip.monitor, max_calls_per_run: Number(e.target.value) } })} />
          </Field>
        </div>
        <div className="mt-3 grid gap-3 sm:grid-cols-4">
          <Field label="Re-check a seller after (days)" hint="scheduled runs reuse a fresh check instead of paying again">
            <input type="number" min={0} step="0.5" className={inputCls} value={trip.monitor.recheck_after_days}
              onChange={(e) => set({ monitor: { ...trip.monitor, recheck_after_days: Number(e.target.value) } })} />
          </Field>
          <Field label="…or when its search price moves ($)" hint="new options and failed checks are always checked">
            <input type="number" min={0} className={inputCls} value={trip.monitor.recheck_price_move}
              onChange={(e) => set({ monitor: { ...trip.monitor, recheck_price_move: Number(e.target.value) } })} />
          </Field>
          <label className="mt-6 flex items-center gap-2 text-sm">
            <input type="checkbox" checked={trip.monitor.alerts} onChange={(e) => set({ monitor: { ...trip.monitor, alerts: e.target.checked } })} />
            Send alerts (Discord)
          </label>
          <Field label="Re-alert after a further drop of ($)" hint="deals beat your price to beat; watched flights alert on drops">
            <input type="number" min={0} className={inputCls} value={trip.monitor.alert_min_drop}
              onChange={(e) => set({ monitor: { ...trip.monitor, alert_min_drop: Number(e.target.value) } })} />
          </Field>
        </div>
        <p className="mt-2 text-xs text-slate-500">Runs while <code>flightlens serve</code> is running. If your Mac was asleep, a missed run happens on wake (within 6 hours).</p>
      </Card>

      {errors.length > 0 && (
        <ul className="rounded-lg bg-rose-50 p-3 text-sm text-rose-700 dark:bg-rose-950 dark:text-rose-300">
          {errors.map((e, i) => <li key={i}>{e}</li>)}
        </ul>
      )}
      <div className="flex gap-2">
        <Button disabled={saving || !newName || !trip.destination} onClick={save}>{saving ? "Saving…" : "Save trip"}</Button>
        <Button variant="secondary" onClick={() => router.back()}>Cancel</Button>
        {name && <span className="ml-auto"><Button variant="danger" onClick={remove}>Delete trip</Button></span>}
      </div>
    </div>
  );
}

function DaySelect({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  return (
    <select className={inputCls} value={value} onChange={(e) => onChange(e.target.value)}>
      {DAYS.map((d) => <option key={d} value={d}>{d[0].toUpperCase() + d.slice(1)}</option>)}
    </select>
  );
}

function WindowInput({ label, value, onChange }: { label: string; value: Window; onChange: (w: Window) => void }) {
  const upd = (k: "start" | "end", v: string) => {
    const next = { start: value?.start ?? null, end: value?.end ?? null, [k]: v || null };
    onChange(next.start || next.end ? next : null);
  };
  return (
    <Field label={label} hint="blank = any time">
      <div className="flex items-center gap-2">
        <input type="time" className={inputCls} value={t5(value?.start)} onChange={(e) => upd("start", e.target.value)} />
        <span className="text-slate-500">to</span>
        <input type="time" className={inputCls} value={t5(value?.end)} onChange={(e) => upd("end", e.target.value)} />
      </div>
    </Field>
  );
}

function LegCard({ title, leg, onChange }: { title: string; leg: LegPrefs; onChange: (l: LegPrefs) => void }) {
  return (
    <Card title={title}>
      <div className="space-y-3">
        <WindowInput label="Departs between (local time)" value={leg.depart_between} onChange={(w) => onChange({ ...leg, depart_between: w })} />
        <WindowInput label="Arrives between (local time)" value={leg.arrive_between} onChange={(w) => onChange({ ...leg, arrive_between: w })} />
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={leg.arrive_same_day} onChange={(e) => onChange({ ...leg, arrive_same_day: e.target.checked })} />
          Must arrive the same day
        </label>
      </div>
    </Card>
  );
}
