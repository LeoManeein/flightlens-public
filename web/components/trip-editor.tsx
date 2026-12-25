"use client";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { AirportPicker, useCities } from "@/components/airport-picker";
import { Changed, ChangesContext, ChangeStrip } from "@/components/changed";
import { Check, Dollars, Preset, Remove, Section, SkipAirlines, Switch, TimeChips, TimeRange, ValueChips } from "@/components/form-controls";
import { Button, Choices, Field, Pill } from "@/components/kit";
import { TripAssistant } from "@/components/trip-assistant";
import { DatePreview, TripDates, useTripDates } from "@/components/trip-dates";
import { cityOf, codesOf, either } from "@/lib/airports";
import { api, LegPrefs, problems, Trip } from "@/lib/api";
import { clock, nights, plural } from "@/lib/format";
import { useMe } from "@/lib/me";
import { activeDates, Change, DateMode, FormState, inForm, show } from "@/lib/trip-fields";
import { WINDOWS, windowOf } from "@/lib/search-times";
import { stopsRule } from "@/lib/trips";

const DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
type Shape = Trip["dates"]["patterns"][number];
const SHAPES: Shape[] = [["fri", "sun"], ["fri", "mon"], ["thu", "sun"], ["thu", "mon"], ["sat", "mon"]].map(([d, r]) => ({ depart: d, return: r }));
const LEAVE: Preset[] = [{ label: "Any time", start: null, end: null }, { label: "Before noon", start: null, end: "12:00" }, { label: "After 6 PM", start: "18:00", end: null }];
const BACK: Preset[] = [{ label: "Any time", start: null, end: null }, { label: "After noon", start: "12:00", end: null }, { label: "After 5 PM", start: "17:00", end: null }];

const blank = (): Trip => ({
  name: "", origin: "", destination: "", outbound_dates: [], inbound_dates: [], target_price: null, reference_observations: [], watch: [],
  dates: { start: null, end: null, patterns: [{ depart: "fri", return: "sun" }], pairs: [], exclude_dates: [], extend_through_holidays: true },
  outbound: { depart_between: null, arrive_between: null, arrive_same_day: false },
  return: { depart_between: null, arrive_between: null, arrive_same_day: false },
  prefs: { max_stops: 1, max_duration_hours: null, carry_on_required: true, exclude_carriers: [],
    min_hours_at_destination: 48, same_home_airport: false, other_city_home: false, pto_day_cost: 150, extra_day_value: 100 },
  monitor: { enabled: false, times: ["07:00"], verify_top: 3, max_calls_per_run: 12,
    recheck_after_days: 3, recheck_price_move: 10, alerts: true, alert_min_drop: 15 },
});

const cap = (s: string) => s[0].toUpperCase() + s.slice(1);
const num = (s: string) => (s ? Number(s) : null);

/** Keyed by trip, so neither the form nor the chat carries over from another trip. */
export default function TripEditor() {
  const name = useSearchParams().get("name");
  return <Editor key={name ?? ""} name={name} />;
}

function Editor({ name }: { name: string | null }) {
  const router = useRouter();
  const friend = useMe()?.role === "friend";  // whose searches are paid as well (services.search_cost)
  const [trip, setTrip] = useState<Trip | null>(null);
  const [newName, setNewName] = useState(name ?? "");
  const [savedName, setSavedName] = useState(name);  // a rename can save before the rest of the form does
  const [errors, setErrors] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [deleting, setDeleting] = useState(false);  // asked to delete, waiting for the second click
  const usesPairs = (trip?.dates.pairs.length ?? 0) > 0 && !(trip?.dates.patterns.length);
  const [mode, setMode] = useState<DateMode>("patterns");

  const [chatOpen, setChatOpen] = useState(false);
  // The form as it is on screen, for the assistant to read when a message is sent and again when the answer lands.
  const live = useRef<FormState | null>(null);
  const [lastChanges, setLastChanges] = useState<Change[]>([]);  // what the assistant's latest answer filled in
  useLayoutEffect(() => { live.current = trip && { ...trip, name: newName, date_mode: mode }; }, [trip, newName, mode]);

  useEffect(() => {
    if (!name) api<{ new_trip: Trip }>("/api/settings/defaults").then((r) => setTrip(r.new_trip)).catch(() => setTrip(blank()));
    if (name) api<Trip>(`/api/trips/${encodeURIComponent(name)}`).then((t) => {
      setTrip(t);
      setMode(t.dates.pairs.length && !t.dates.patterns.length ? "pairs" : "patterns");
    }).catch(() => setErrors(["This trip couldn’t be loaded. It may have been renamed or deleted."]));
  }, [name]);

  const form: FormState | null = trip && { ...trip, name: newName, date_mode: mode };
  const dates = form && activeDates(form);
  const pairs = (dates?.pairs ?? []).filter(([a, b]) => a && b && a <= b);
  const datesDone = !!dates && (mode === "patterns" ? !!(dates.start && dates.end && dates.patterns.length) : pairs.length > 0);
  const preview = useTripDates(datesDone ? { ...dates, pairs } : null);

  const cities = useCities();

  if (!trip || !form || !dates) return <p className="page text-muted">{errors[0] ?? "Loading…"}</p>;
  const set = (patch: Partial<Trip>) => setTrip({ ...trip, ...patch });
  const setDates = (patch: Partial<Trip["dates"]>) => set({ dates: { ...trip.dates, ...patch } });
  const setPrefs = (patch: Partial<Trip["prefs"]>) => set({ prefs: { ...trip.prefs, ...patch } });
  const setMonitor = (patch: Partial<Trip["monitor"]>) => set({ monitor: { ...trip.monitor, ...patch } });

  const applyForm = ({ date_mode, ...next }: FormState) => {
    setTrip(next); setNewName(next.name); setMode(date_mode);
  };

  const highlighted = lastChanges.filter((c) => inForm(form, c));
  const reversed = dates.pairs.some(([a, b]) => a && b && b < a);
  const oneWay = [...(trip.outbound_dates ?? []), ...(trip.inbound_dates ?? [])].filter(Boolean).length;
  const homes = codesOf(trip.origin), both = homes.filter((c) => codesOf(trip.destination).includes(c));
  const towns = [...new Set(codesOf(trip.destination).map((c) => cityOf(cities, c)?.name ?? c))];
  const missing = [!trip.origin && "where from", !trip.destination && "where to", both.length > 0 && `different airports to leave from and go to (${both.join(", ")} is in both)`, !newName && "a trip name", reversed ? "a return date after you leave" : !datesDone && !oneWay && "dates"].filter((m) => m !== false);
  const ready = !missing.length;
  const part = windowOf(trip.monitor.times);
  const scheduled = trip.monitor.enabled || highlighted.some((c) => SCHEDULE.includes(c.field));

  const save = async () => {
    setSaving(true); setErrors([]);
    const target = (newName || trip.name).trim().toLowerCase().replace(/\s+/g, "-");
    const body: Trip = {
      ...trip,
      name: target,
      outbound_dates: (trip.outbound_dates ?? []).filter(Boolean),
      inbound_dates: (trip.inbound_dates ?? []).filter(Boolean),
      dates,
      monitor: { ...trip.monitor, times: trip.monitor.times.filter(Boolean) },
    };
    try {
      if (savedName && target !== savedName) {  // rename first: carries runs, checks, jobs and quotes over
        await api(`/api/trips/${encodeURIComponent(savedName)}/rename`, { method: "POST", body: JSON.stringify({ name: target }) });
        setSavedName(target);
      }
      await api(`/api/trips/${encodeURIComponent(target)}`, {
        method: "PUT",
        headers: name ? undefined : { "If-None-Match": "*" },
        body: JSON.stringify(body),
      });
      router.push(`/trip?name=${encodeURIComponent(target)}`);
    } catch (e) {
      setErrors(problems(e));
    } finally { setSaving(false); }
  };

  const remove = async () => {
    if (!savedName) return;  // the saved name, not what is typed in the Name box
    try {
      await api(`/api/trips/${encodeURIComponent(savedName)}`, { method: "DELETE" });
      router.push("/");
    } catch (e) { setErrors(problems(e)); }
  };

  return (
    <ChangesContext value={highlighted}>
    <div className={`edit ${chatOpen ? "chat" : ""}`}>
    <div className="form">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="min-w-0 break-words">{savedName ? `Edit ${savedName}` : "New trip"}</h1>
        {!chatOpen && <Button onClick={() => setChatOpen(true)}>Fill in with AI</Button>}
      </div>
      {!chatOpen && <ChangeStrip changes={highlighted} onClear={() => setLastChanges([])} />}

      <div className="route">
        <Changed field="origin"><AirportPicker label="From" value={trip.origin} onChange={(origin) => set({ origin })} /></Changed>
        <button type="button" aria-label="Swap airports" title="Swap airports" className="swap" onClick={() => set({ origin: trip.destination, destination: trip.origin })}>
          <svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d="M4 8h15M15 4l4 4-4 4M20 16H5M9 12l-4 4 4 4" /></svg>
        </button>
        <Changed field="destination"><AirportPicker label="To" value={trip.destination} onChange={(destination) => set({ destination })} /></Changed>
        {(homes.length > 1 || trip.prefs.same_home_airport) && (
          <Changed field="prefs.same_home_airport" className="route-rule">
            <Check checked={trip.prefs.same_home_airport} onChange={(same_home_airport) => setPrefs({ same_home_airport })}
              hint={homes.length > 1 ? `Off: you might leave from ${homes[0]} and land back at ${homes[homes.length - 1]} if that’s better.` : undefined}>Fly home to the airport I left from</Check>
          </Changed>
        )}
        {((cities.length > 0 && towns.length > 1) || trip.prefs.other_city_home) && (
          <Changed field="prefs.other_city_home" className="route-rule">
            <Check checked={trip.prefs.other_city_home} onChange={(other_city_home) => setPrefs({ other_city_home })}
              hint={towns.length > 1 ? `You might land in ${towns[0]} and fly home from ${towns[towns.length - 1]}. Getting between them isn’t in the price.` : undefined}>I can fly home from a different city</Check>
          </Changed>
        )}
      </div>
      <div className="pair-grid mb-6">
        <Changed field="target_price"><Field label="Target price, round trip">
          <Dollars placeholder="Optional" value={trip.target_price} onChange={(target_price) => set({ target_price })} />
        </Field></Changed>
        <Changed field="name"><Field label="Trip name" hint={name ? "Renaming keeps this trip’s history." : undefined}>
          <input className="input" placeholder="e.g. spring-break" value={newName} onChange={(e) => setNewName(e.target.value.toLowerCase().replace(/\s+/g, "-"))} />
        </Field></Changed>
      </div>

      <section className="block-row">
        <h2>When</h2>
        <div className="when">
          <div className="grid min-w-0 gap-4.5">
            <Changed field="date_mode"><Choices label="Kind of dates">
              <Pill on={mode === "patterns"} onClick={() => setMode("patterns")}>Flexible weekends</Pill>
              <Pill on={mode === "pairs"} onClick={() => { setMode("pairs"); if (!trip.dates.pairs.length) setDates({ pairs: [["", ""]] }); }}>Exact dates</Pill>
            </Choices></Changed>
            {mode === "patterns" ? (
              <>
                <div className="grid grid-cols-2 gap-x-3">
                  <Changed field="dates.start"><Field label="Leave on or after"><input type="date" className="input min-w-0" value={trip.dates.start ?? ""} onChange={(e) => setDates({ start: e.target.value || null })} /></Field></Changed>
                  <Changed field="dates.end"><Field label="Leave on or before"><input type="date" className="input min-w-0" value={trip.dates.end ?? ""} onChange={(e) => setDates({ end: e.target.value || null })} /></Field></Changed>
                </div>
                <Changed field="dates.patterns"><Shapes value={trip.dates.patterns} onChange={(patterns) => setDates({ patterns })} /></Changed>
              </>
            ) : (
              <Changed field="dates.pairs" className="space-y-2.5">
                {trip.dates.pairs.map((p, i) => (
                  <div key={i}>
                    <div className="flex items-end gap-2">
                      <div className="grid min-w-0 flex-1 grid-cols-2 gap-2">
                        <Field label="Leave"><input type="date" className="input min-w-0" value={p[0]} onChange={(e) => setDates({ pairs: trip.dates.pairs.map((x, j) => j === i ? [e.target.value, x[1]] : x) })} /></Field>
                        <Field label="Return"><input type="date" className="input min-w-0" value={p[1]} min={p[0] || undefined} onChange={(e) => setDates({ pairs: trip.dates.pairs.map((x, j) => j === i ? [x[0], e.target.value] : x) })} /></Field>
                      </div>
                      <Remove label={`Remove trip ${i + 1}`} onClick={() => setDates({ pairs: trip.dates.pairs.filter((_, j) => j !== i) })} />
                    </div>
                    {p[0] && p[1] && p[1] < p[0] && <p className="mt-1 text-sm font-medium">The return is before you leave.</p>}
                  </div>
                ))}
                <Button onClick={() => setDates({ pairs: [...trip.dates.pairs, ["", ""]] })}>Add another trip</Button>
              </Changed>
            )}
            <Changed field="dates.extend_through_holidays">
              <Check checked={trip.dates.extend_through_holidays} onChange={(extend_through_holidays) => setDates({ extend_through_holidays })}
                hint="If you’d return into a holiday, also search coming back on its last day off.">Stay through long weekends</Check>
            </Changed>
            {usesPairs && mode === "patterns" && <p className="text-sm font-medium">Saving with flexible weekends drops the exact dates.</p>}
          </div>
          <TripDates complete={datesDone} preview={preview} />
        </div>
      </section>

      <section className="block-row">
        <h2>Flight rules</h2>
        <div className="pair-grid">
          <Changed field="prefs.max_stops"><Choices label="Stops">
            {["Nonstop", "Up to 1", "Up to 2"].map((l, n) => <Pill key={l} on={trip.prefs.max_stops === n} onClick={() => setPrefs({ max_stops: n })}>{l}</Pill>)}
          </Choices></Changed>
          <Changed field="prefs.min_hours_at_destination"><MinimumStay value={trip.prefs.min_hours_at_destination} onChange={(min_hours_at_destination) => setPrefs({ min_hours_at_destination })} /></Changed>
          <Changed field="outbound.depart_between"><TimeChips label="Leave home" presets={LEAVE} value={trip.outbound.depart_between} onChange={(w) => set({ outbound: { ...trip.outbound, depart_between: w } })} /></Changed>
          <Changed field="return.depart_between"><TimeChips label="Head back" presets={BACK} value={trip.return.depart_between} onChange={(w) => set({ return: { ...trip.return, depart_between: w } })} /></Changed>
        </div>
        <Changed field="prefs.carry_on_required" className="mt-4.5">
          <Check checked={trip.prefs.carry_on_required} onChange={(carry_on_required) => setPrefs({ carry_on_required })}>Fare must include a full-size carry-on</Check>
        </Changed>
        <TightStay trip={trip} preview={preview} onFix={(min_hours_at_destination) => setPrefs({ min_hours_at_destination })} />
      </section>

      <section className="block-row">
        <Changed field="monitor.enabled">
          <div className="flex items-center justify-between gap-4">
            <div>
              <h2 className="!mb-0">Search this trip every day</h2>
              <p className="text-sm text-muted">{trip.monitor.enabled ? friend ? `Each search uses up to ${trip.monitor.max_calls_per_run} of your SerpApi searches, fewer if the month is running short.` : "Searching is free. Confirming prices uses your paid checks." : "Off. Search it yourself whenever you like."}</p>
            </div>
            <Switch label="Search this trip every day" checked={trip.monitor.enabled} onChange={(enabled) => setMonitor({ enabled })} />
          </div>
        </Changed>
        {scheduled && (
          <Changed field="monitor.times" className="mt-3.5">
            <Choices label="When to search">
              {WINDOWS.map((w) => <Pill key={w.id} on={part === w} onClick={() => setMonitor({ times: [w.id] })}>{w.label}</Pill>)}
              <Pill on={!part} onClick={() => part && setMonitor({ times: ["07:00"] })}>Exact times</Pill>
            </Choices>
            {part ? <p className="hint">Runs once a day {part.hours}, at the same time each day.</p> : <div className="mt-3">
              <ValueChips type="time" label="Search at" values={trip.monitor.times} onChange={(times) => setMonitor({ times })} />
              {friend && <p className="hint">Starts within half an hour after, so everyone’s searches don’t run at once.</p>}
            </div>}
            {!trip.monitor.times.some(Boolean) && <p className="mt-1.5 text-sm font-medium">Add a time, or it won’t run.</p>}
          </Changed>
        )}
      </section>

      <div className="rows">
        <Confirming friend={friend} monitor={trip.monitor} scheduled={scheduled} onChange={setMonitor} />
        <Section title="Airlines, travel time and arrival" value={limits(trip)}
          fields={["prefs.exclude_carriers", "prefs.max_duration_hours", "outbound.arrive_between", "outbound.arrive_same_day", "return.arrive_between", "return.arrive_same_day"]}>
          <div className="pair-grid">
            <Changed field="prefs.exclude_carriers"><SkipAirlines label="Airlines to skip" codes={trip.prefs.exclude_carriers} onChange={(exclude_carriers) => setPrefs({ exclude_carriers })} /></Changed>
            <Changed field="prefs.max_duration_hours"><Field label="Longest travel time each way, in hours">
              <input type="number" min={0} step="0.5" placeholder="No limit" className="input" value={trip.prefs.max_duration_hours ?? ""} onChange={(e) => setPrefs({ max_duration_hours: num(e.target.value) })} />
            </Field></Changed>
            <Arrival id="outbound" title={`Land in ${either(trip.destination) || "the destination"} between`} leg={trip.outbound} onChange={(outbound) => set({ outbound })} />
            <Arrival id="return" title={`Land back in ${either(trip.origin) || "your home airport"} between`} leg={trip.return} onChange={(leg) => set({ return: leg })} />
          </div>
        </Section>
        <Section title="How trips are ranked" value={`Day off $${trip.prefs.pto_day_cost}, extra day there $${trip.prefs.extra_day_value}`} fields={["prefs.pto_day_cost", "prefs.extra_day_value"]}>
          <div className="pair-grid">
            <Changed field="prefs.pto_day_cost"><Field label="A day off work costs me" hint="Weekends and holidays are free.">
              <Dollars value={trip.prefs.pto_day_cost} onChange={(v) => setPrefs({ pto_day_cost: v ?? 0 })} />
            </Field></Changed>
            <Changed field="prefs.extra_day_value"><Field label="An extra day there is worth" hint="How much more you’d pay to stay 24 hours longer.">
              <Dollars value={trip.prefs.extra_day_value} onChange={(v) => setPrefs({ extra_day_value: v ?? 0 })} />
            </Field></Changed>
          </div>
          <p className="hint !mt-3">
            Lowest total first: the fare, plus ${trip.prefs.pto_day_cost} for each day off work, minus ${trip.prefs.extra_day_value} for each full day there.
          </p>
        </Section>
        <Section title="Dates to skip" value={trip.dates.exclude_dates.some(Boolean) ? show("exclude_dates", trip.dates.exclude_dates.filter(Boolean)) : "None"} fields={["dates.exclude_dates"]}>
          <p className="mb-2.5 text-sm text-muted">Never leave or return on these days.</p>
          <Changed field="dates.exclude_dates"><ValueChips type="date" label="Dates to skip" values={trip.dates.exclude_dates} onChange={(exclude_dates) => setDates({ exclude_dates })} /></Changed>
        </Section>
        <Section title="One-way flights" value={oneWay ? plural(oneWay, "date") : "None"} fields={["outbound_dates", "inbound_dates"]}>
          <p className="mb-3 text-sm text-muted">Also search these days one way, for when you have another way there or back.</p>
          <div className="pair-grid">
            <Changed field="outbound_dates"><span className="label">Going to {either(trip.destination) || "?"}</span>
              <ValueChips type="date" label="One-way dates going" values={trip.outbound_dates ?? []} onChange={(outbound_dates) => set({ outbound_dates })} /></Changed>
            <Changed field="inbound_dates"><span className="label">Coming back to {either(trip.origin) || "?"}</span>
              <ValueChips type="date" label="One-way dates coming back" values={trip.inbound_dates ?? []} onChange={(inbound_dates) => set({ inbound_dates })} /></Changed>
          </div>
        </Section>
      </div>

      {name && (
        <div className="mt-5 flex min-h-10 flex-wrap items-center gap-2.5 text-sm">
          {deleting ? <>
            <span>Delete {savedName}? Its search history stays saved.</span>
            <Button autoFocus className="!py-1.5" onClick={remove}>Delete it</Button>
            <button type="button" className="link" onClick={() => setDeleting(false)}>Keep it</button>
          </> : <button type="button" className="link" onClick={() => setDeleting(true)}>Delete this trip</button>}
        </div>
      )}

      <div data-field="save" className="save-bar">
        {errors.length > 0 && (
          <ul role="alert" className="max-h-40 w-full overflow-y-auto border-b border-line pb-2.5 font-medium">
            {errors.map((e, i) => <li key={i}>{e}</li>)}
          </ul>
        )}
        <div className="min-w-0 flex-1 sm:basis-60">
          <p className="font-medium">{either(trip.origin) || "?"} to {either(trip.destination) || "?"}{trip.target_price ? `, target $${trip.target_price}` : ""}</p>
          <p className="text-sm text-muted">{missing.length ? `Still needed: ${missing.join(", ")}` : summary(trip, preview, oneWay)}</p>
        </div>
        <div className="flex gap-2">
          <Button className="max-sm:hidden" onClick={() => router.back()}>Cancel</Button>
          <Button kind="go" disabled={saving || reversed || both.length > 0 || !newName || !trip.origin || !trip.destination} onClick={save}>{saving ? "Saving…" : "Save trip"}</Button>
        </div>
      </div>
    </div>
    <TripAssistant open={chatOpen} onClose={() => setChatOpen(false)} form={form} live={live} editing={savedName} ready={ready}
      onAnswer={(next, changes) => { if (changes.length) applyForm(next); setLastChanges(changes); }} onUndo={applyForm} />
    </div>
    </ChangesContext>
  );
}

function summary(trip: Trip, { trips }: DatePreview, oneWay: number): string {
  const leave = trip.outbound.depart_between;
  return [
    trips?.length ? plural(trips.length, "trip") : trips && !oneWay ? "no matching trips" : null,
    oneWay ? plural(oneWay, "one-way date") : null,
    stopsRule(trip.prefs.max_stops).toLowerCase(),
    leave && `leaving ${show("depart_between", leave)}`,
    trip.monitor.enabled ? "searched every day" : "searched when you ask",
  ].filter(Boolean).join(", ");
}

function limits({ prefs, outbound, return: back }: Trip): string {
  return [
    prefs.exclude_carriers.length ? `Skip ${show("prefs.exclude_carriers", prefs.exclude_carriers)}` : null,
    prefs.max_duration_hours ? `up to ${prefs.max_duration_hours} h` : null,
    [outbound, back].some((l) => l.arrive_between || l.arrive_same_day) ? "arrival limits" : null,
  ].filter(Boolean).join(", ").replace(/^./, (c) => c.toUpperCase()) || "No limits";
}

/** Which weekdays to leave and return on: common ones as buttons, any other pair behind "Other days". */
function Shapes({ value, onChange }: { value: Shape[]; onChange: (v: Shape[]) => void }) {
  const [other, setOther] = useState<Shape | null>(null);
  const is = (a: Shape) => (b: Shape) => a.depart === b.depart && a.return === b.return;
  const add = (p: Shape) => { if (!value.some(is(p))) onChange([...value, p]); };
  const days = (key: keyof Shape, label: string) => other && (
    <Field label={label}>
      <span className="picker block"><select className="input" value={other[key]} onChange={(e) => setOther({ ...other, [key]: e.target.value })}>
        {DAYS.map((d) => <option key={d} value={d}>{cap(d)}</option>)}
      </select></span>
    </Field>
  );
  return (
    <div className="space-y-2.5">
      <Choices label="Trip shape, pick any">
        {[...SHAPES, ...value.filter((p) => !SHAPES.some(is(p)))].map((p) => {
          const on = value.some(is(p));
          return <Pill key={p.depart + p.return} on={on} onClick={() => (on ? onChange(value.filter((x) => !is(p)(x))) : add(p))}>{cap(p.depart)} to {cap(p.return)}</Pill>;
        })}
        <Pill on={!!other} onClick={() => setOther(other ? null : { depart: "wed", return: "sun" })}>Other days</Pill>
      </Choices>
      {other && (
        <div className="flex items-end gap-2">
          {days("depart", "Leave on")}{days("return", "Return on")}
          <Button onClick={() => { add(other); setOther(null); }}>Add</Button>
        </div>
      )}
    </div>
  );
}

function MinimumStay({ value, onChange }: { value: number | null; onChange: (v: number | null) => void }) {
  const hours = value ?? 0;
  return (
    <div>
      <div className="flex items-center justify-between gap-2">
        <span className="label !mb-0">Shortest time there</span>
        <span className="flex items-center gap-1.5 text-sm">
          <input type="number" min={0} aria-label="Shortest time there, in hours" placeholder="None" className="input !min-h-8 !w-19 !py-1 text-right" value={value ?? ""} onChange={(e) => onChange(num(e.target.value))} /> hours
        </span>
      </div>
      <input type="range" min={0} max={Math.max(96, hours)} step={hours % 4 ? 1 : 4} aria-label="Shortest time there" aria-valuetext={hours ? `${hours} hours` : "No minimum"}
        className="h-8 w-full" value={hours} onChange={(e) => onChange(Number(e.target.value) || null)} />
    </div>
  );
}

const ROOM = 6;  // hours beyond the minimum stay below which the flight itself, and finding one, gets hard

/** The time rules can contradict each other and quietly rule everything out, so say so before a search does. */
function TightStay({ trip, preview, onFix }: { trip: Trip; preview: DatePreview; onFix: (hours: number) => void }) {
  const min = trip.prefs.min_hours_at_destination;
  if (!min || !preview.trips?.length) return null;
  const hour = (t: string | null | undefined, blank: number) => (t ? Number(t.slice(0, 2)) + Number(t.slice(3, 5)) / 60 : blank);
  const leave = trip.outbound.depart_between?.start, back = trip.return.depart_between?.end;
  const away = preview.trips.map((t) => nights(t) * 24 - hour(leave, 0) + hour(back, 24));
  const tight = away.filter((h) => h - min < ROOM + 0.01).length;
  if (!tight) return null;
  const shortest = Math.min(...away), fix = Math.floor((shortest - 2 * ROOM) / 4) * 4;
  const rules = [leave && `leaving after ${clock(leave)}`, back && `heading back by ${clock(back)}`].filter(Boolean).join(" and ");
  return (
    <div role="status" className="warn rise mt-4 flex flex-wrap items-center gap-x-3 gap-y-2 text-sm">
      <p className="min-w-0 flex-1 basis-64">
        {tight === away.length ? "These trips leave" : `${tight} of these ${away.length} trips leave`} little or no room for {min} hours there. The shortest gives
        you {Math.max(0, Math.round(shortest))} hours at most{rules && `, ${rules}`}, and the flight there comes out of that.
      </p>
      {fix > 0 && fix < min && <Button className="!py-1.5" onClick={() => onFix(fix)}>Use {fix} hours</Button>}
    </div>
  );
}

function Arrival({ id, title, leg, onChange }: { id: "outbound" | "return"; title: string; leg: LegPrefs; onChange: (l: LegPrefs) => void }) {
  return (
    <div className="space-y-3">
      <Changed field={`${id}.arrive_between`}><span className="label">{title}</span>
        <TimeRange label={title} value={leg.arrive_between} onChange={(w) => onChange({ ...leg, arrive_between: w })} /></Changed>
      <Changed field={`${id}.arrive_same_day`}><Check checked={leg.arrive_same_day} onChange={(arrive_same_day) => onChange({ ...leg, arrive_same_day })}>Must land the day it leaves</Check></Changed>
    </div>
  );
}

/** Settings that only automatic searches use. The others also apply when a search is started by hand. */
const SCHEDULE = ["monitor.times", "monitor.recheck_after_days", "monitor.recheck_price_move"];

function Confirming({ monitor: m, scheduled, friend, onChange }: { monitor: Trip["monitor"]; scheduled: boolean; friend: boolean; onChange: (patch: Partial<Trip["monitor"]>) => void }) {
  const count = (key: "verify_top" | "max_calls_per_run" | "recheck_after_days", label: string, hint: string, max?: number) => (
    <Changed field={`monitor.${key}`}><Field label={label} hint={hint}>
      <input type="number" min={0} max={max} step={key === "recheck_after_days" ? 0.5 : 1} className="input" value={m[key]} onChange={(e) => onChange({ [key]: Number(e.target.value) })} />
    </Field></Changed>
  );
  const dollars = (key: "recheck_price_move" | "alert_min_drop", label: string, hint: string) => (
    <Changed field={`monitor.${key}`}><Field label={label} hint={hint}><Dollars value={m[key]} onChange={(v) => onChange({ [key]: v ?? 0 })} /></Field></Changed>
  );
  return (
    <Section title={friend ? "Paid searches and alerts" : "Confirming prices and alerts"} fields={["monitor.verify_top", "monitor.max_calls_per_run", "monitor.recheck_after_days", "monitor.recheck_price_move", "monitor.alerts", "monitor.alert_min_drop"]}
      value={`${friend ? `Up to ${m.max_calls_per_run} a run` : m.verify_top ? `Best ${m.verify_top}, up to ${plural(m.max_calls_per_run, "paid check")}` : "Free searches only"}, alerts ${m.alerts ? "on" : "off"}`}>
      <p className="mb-3.5 text-sm text-muted">Also used when you choose “Search and confirm” yourself.</p>
      <div className="pair-grid">
        {count("verify_top", "Confirm prices for the best", friend ? "0 means searching only." : "0 means free searches only.", 10)}
        {count("max_calls_per_run", friend ? "Most paid searches per run" : "Most paid checks per search", friend ? "Each day you could leave or return takes 1, a round trip 2, and confirming a price 2 to 4. Automatic searches may get fewer, so the month’s searches last." : "Each option takes 2 to 4. Automatic searches may get fewer, so the month’s checks last.")}
        {scheduled && count("recheck_after_days", "Confirm again after, in days", "Automatic searches reuse the last check until then.")}
        {scheduled && dollars("recheck_price_move", "Or when the price moves by", "New options and failed checks are always checked.")}
        {dollars("alert_min_drop", "Alert again after a further drop of", "For the same option.")}
        <Changed field="monitor.alerts" className="sm:self-center"><Check checked={m.alerts} onChange={(alerts) => onChange({ alerts })}>Send Discord alerts</Check></Changed>
      </div>
    </Section>
  );
}
