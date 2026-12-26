"use client";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { AirportPicker, useCities } from "@/components/airport-picker";
import { Changed, ChangesContext, ChangeStrip, jumpTo } from "@/components/changed";
import { FlightTime, TimeThere } from "@/components/flight-times";
import { HowOften } from "@/components/how-often";
import { Check, Dollars, Remove, Section, SkipAirlines, ValueChips } from "@/components/form-controls";
import { Button, Choices, Field, Pill } from "@/components/kit";
import { emptyPlace, StopsEditor, typed, useTourPlan } from "@/components/stops-editor";
import { Invitation, TripAssistant } from "@/components/trip-assistant";
import { DatePreview, TripDates, useTripDates } from "@/components/trip-dates";
import { cityOf, codesOf, either } from "@/lib/airports";
import { api, AssistantStatus, problems, TourPlan, Trip } from "@/lib/api";
import { list, plural, windowText } from "@/lib/format";
import { useMe } from "@/lib/me";
import { morph } from "@/lib/morph";
import { activeDates, ANY_TIME, Change, DateMode, FormState, inForm, show, TOUR_FLIGHTS, withTimes } from "@/lib/trip-fields";
import { everyText, whenRuns, WINDOWS, windowOf } from "@/lib/search-times";
import { stopsRule } from "@/lib/trips";

const DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
type Shape = Trip["dates"]["patterns"][number];
const SHAPES: Shape[] = [["fri", "sun"], ["fri", "mon"], ["thu", "sun"], ["thu", "mon"], ["sat", "mon"]].map(([d, r]) => ({ depart: d, return: r }));

const blank = (): Trip => ({
  name: "", origin: "", destination: "", outbound_dates: [], inbound_dates: [], target_price: null, reference_observations: [], watch: [],
  dates: { start: null, end: null, patterns: [{ depart: "fri", return: "sun" }], pairs: [], exclude_dates: [], extend_through_holidays: true },
  outbound: { depart_between: null, arrive_between: null, arrive_same_day: false },
  return: { depart_between: null, arrive_between: null, arrive_same_day: false },
  prefs: { max_stops: 1, max_duration_hours: null, carry_on_required: true, exclude_carriers: [],
    min_hours_at_destination: null, same_home_airport: false, other_city_home: false, pto_day_cost: 150, extra_day_value: 100 },
  monitor: { enabled: false, weekday: null, times: ["07:00"], verify_top: 3, max_calls_per_run: 12,
    recheck_after_days: 3, recheck_price_move: 10, alerts: true, alert_min_drop: 15 },
});

const cap = (s: string) => s[0].toUpperCase() + s.slice(1);
const num = (s: string) => (s ? Number(s) : null);

/** Keyed by trip, so neither the form nor the chat carries over from another trip. */
export default function TripEditor() {
  const params = useSearchParams(), name = params.get("name");
  return <Editor key={name ?? ""} name={name} at={params.get("at")} />;
}

/** `at`: the field to scroll to first, when a link from the Trip page is about one. */
function Editor({ name, at }: { name: string | null; at: string | null }) {
  const router = useRouter();
  const me = useMe(), friend = me?.role === "friend";  // whose searches are paid as well (services.search_cost)
  const [trip, setTrip] = useState<Trip | null>(null);
  const [newName, setNewName] = useState(name ?? "");
  const [savedName, setSavedName] = useState(name);  // a rename can save before the rest of the form does
  const [errors, setErrors] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [deleting, setDeleting] = useState(false);  // asked to delete, waiting for the second click
  const usesPairs = (trip?.dates.pairs.length ?? 0) > 0 && !(trip?.dates.patterns.length);
  const [mode, setMode] = useState<DateMode>("patterns");

  const [chatOpen, setChatOpen] = useState(false), [chatClosed, setChatClosed] = useState(false);  // closed: after it was open
  const closeChat = useCallback(() => { setChatOpen(false); setChatClosed(true); }, []);
  const [ai, setAi] = useState<AssistantStatus | null>(null);
  useEffect(() => { api<AssistantStatus>("/api/trip-assistant").then(setAi).catch(() => {}); }, []);
  const aiOff = friend && ai?.available === false;
  // The form as it is on screen, for the assistant to read when a message is sent and again when the answer lands.
  const live = useRef<FormState | null>(null);
  const [lastChanges, setLastChanges] = useState<Change[]>([]);  // what the assistant's latest answer filled in
  useLayoutEffect(() => { live.current = trip && { ...trip, name: newName, date_mode: mode }; }, [trip, newName, mode]);

  useEffect(() => {
    if (!name) api<{ new_trip: Trip }>("/api/settings/defaults").then((r) => setTrip(r.new_trip)).catch(() => setTrip(blank()));
    if (name) api<Trip>(`/api/trips/${encodeURIComponent(name)}`).then((t) => {
      setTrip(t.tour ? { ...t, tour: withTimes(t.tour) } : t);
      setMode(t.dates.pairs.length && !t.dates.patterns.length ? "pairs" : "patterns");
    }).catch(() => setErrors(["This trip couldn’t be loaded. It may have been renamed or deleted."]));
  }, [name]);

  const loaded = !!trip;
  useEffect(() => { if (loaded && at) jumpTo(at); }, [loaded, at]);

  const form: FormState | null = trip && { ...trip, name: newName, date_mode: mode };
  const dates = form && activeDates(form);
  const pairs = (dates?.pairs ?? []).filter(([a, b]) => a && b && a <= b);
  const datesDone = !!dates && (mode === "patterns" ? !!(dates.start && dates.end && dates.patterns.length) : pairs.length > 0);
  const preview = useTripDates(datesDone ? { ...dates, pairs } : null);

  const { plan, retry } = useTourPlan(trip?.origin ?? "", trip?.tour ?? null);
  const cities = useCities();

  if (!trip || !form || !dates) return <p className="page text-muted">{errors[0] ?? "Loading…"}</p>;
  const set = (patch: Partial<Trip>) => setTrip({ ...trip, ...patch });
  const setDates = (patch: Partial<Trip["dates"]>) => set({ dates: { ...trip.dates, ...patch } });
  const setPrefs = (patch: Partial<Trip["prefs"]>) => set({ prefs: { ...trip.prefs, ...patch } });
  const setMonitor = (patch: Partial<Trip["monitor"]>) => set({ monitor: { ...trip.monitor, ...patch } });

  const applyForm = ({ date_mode, ...next }: FormState) => {
    const apply = () => { setTrip(next); setNewName(next.name); setMode(date_mode); };
    if (!next.tour === !trip.tour) apply(); else morph(apply);
  };

  const highlighted = lastChanges.filter((c) => inForm(form, c));
  const reversed = dates.pairs.some(([a, b]) => a && b && b < a);
  const oneWay = [...(trip.outbound_dates ?? []), ...(trip.inbound_dates ?? [])].filter(Boolean).length;
  const tour = trip.tour ?? null, bookable = !!plan && !plan.problem;
  // Only flights that are searched have times. In any order, any of the stops can be the first.
  const flying = tour?.places.map((p) => p.by === "fly") ?? [];
  const flown = tour ? TOUR_FLIGHTS.filter(([part]) => part === "home" ? tour.home_by === "fly" : part === "there" ? flying[0] || (tour.any_order && flying.some(Boolean)) : flying.slice(tour.any_order ? 0 : 1).some(Boolean)) : [];
  const homes = codesOf(trip.origin), both = tour ? [] : homes.filter((c) => codesOf(trip.destination).includes(c));
  const towns = [...new Set(codesOf(trip.destination).map((c) => cityOf(cities, c)?.name ?? c))];
  const missing = tour ? [!trip.origin && "where from", tour.places.some((p) => !p.place) && "a city for every stop", !(typed(tour.leave) && typed(tour.back)) && "the days you leave and fly home", !newName && "a trip name"].filter((m) => m !== false)
    : [!trip.origin && "where from", !trip.destination && "where to", both.length > 0 && `different airports to leave from and go to (${both.join(", ")} is in both)`, !newName && "a trip name", reversed ? "a return date after you leave" : !datesDone && !oneWay && "dates"].filter((m) => m !== false);
  const ready = !missing.length;
  const part = windowOf(trip.monitor.times);
  const runs = trip.monitor.times.filter(Boolean).length;
  const scheduled = trip.monitor.enabled || highlighted.some((c) => SCHEDULE.includes(c.field));

  // What a saved trip with one stop has that a list of stops replaces. Still here until it is saved.
  const watching = trip.watch.length, replaces = !!tour && !!savedName && !!(trip.dates.pairs.length || trip.dates.patterns.length || oneWay || watching);

  const addStop = () => {
    const [leave, back] = pairs[0] ?? ["", ""];
    morph(() => set({ tour: { leave, back, flex_days: 0, any_order: false, home_by: "fly", places: [{ ...emptyPlace, place: trip.destination }, emptyPlace],
      there: trip.outbound, between: ANY_TIME, home: trip.return } }));
  };

  const save = async () => {
    setSaving(true); setErrors([]);
    const target = (newName || trip.name).trim().toLowerCase().replace(/\s+/g, "-");
    const body: Trip = {
      ...trip,
      name: target,
      outbound_dates: (trip.outbound_dates ?? []).filter(Boolean),
      inbound_dates: (trip.inbound_dates ?? []).filter(Boolean),
      dates,
      ...(tour && { destination: tour.places[0].place }),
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

  const homeRule = (homes.length > 1 || trip.prefs.same_home_airport) && (
    <Changed field="prefs.same_home_airport" className="route-rule">
      <Check checked={trip.prefs.same_home_airport} onChange={(same_home_airport) => setPrefs({ same_home_airport })}
        hint={homes.length > 1 ? `Off: you might leave from ${homes[0]} and land back at ${homes[homes.length - 1]} if that’s better.` : undefined}>Fly home to the airport I left from</Check>
    </Changed>
  );
  return (
    <ChangesContext value={highlighted}>
    <div className={`edit ${chatOpen ? "chat" : ""}`}>
    <div className="form">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="form-title min-w-0 break-words">{savedName ? `Edit ${savedName}` : "New trip"}</h1>
        {!aiOff && <Invitation editing={!!savedName} open={chatOpen} back={chatClosed && !chatOpen} onOpen={() => setChatOpen(true)} />}
      </div>
      {!name && !tour && <p className="hint">Works best once you know roughly where and when. Still deciding? <a className="link" href="https://www.google.com/travel/explore" target="_blank" rel="noopener noreferrer">See where you could go on Google Flights<span aria-hidden> ↗</span><span className="sr-only">, opens a new tab</span></a>, then come back.</p>}
      {!chatOpen && <ChangeStrip changes={highlighted} onClear={() => setLastChanges([])} />}

      {tour ? (
        <StopsEditor origin={trip.origin} tour={tour} plan={plan} retry={retry} friend={friend} cities={cities} homeRule={homeRule} onOrigin={(origin) => set({ origin })} onChange={(tour) => set({ tour })}
          onOne={(destination) => morph(() => set({ tour: null, destination, outbound: tour.there ?? trip.outbound, return: tour.home ?? trip.return }))} />
      ) : (
      <div className="route">
        <Changed field="origin"><AirportPicker label="From" value={trip.origin} onChange={(origin) => set({ origin })} /></Changed>
        <button type="button" aria-label="Swap airports" title="Swap airports" className="swap" onClick={() => set({ origin: trip.destination, destination: trip.origin })}>
          <svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d="M4 8h15M15 4l4 4-4 4M20 16H5M9 12l-4 4 4 4" /></svg>
        </button>
        <Changed field="destination"><AirportPicker label="To" value={trip.destination} onChange={(destination) => set({ destination })} /></Changed>
        {homeRule}
        {((cities.length > 0 && towns.length > 1) || trip.prefs.other_city_home) && (
          <Changed field="prefs.other_city_home" className="route-rule">
            <Check checked={trip.prefs.other_city_home} onChange={(other_city_home) => setPrefs({ other_city_home })}
              hint={towns.length > 1 ? `You might land in ${towns[0]} and fly home from ${towns[towns.length - 1]}. Getting between them isn’t in the price.` : undefined}>I can fly home from a different city</Check>
          </Changed>
        )}
        <div className="route-rule flex flex-wrap items-center gap-x-3 gap-y-2">
          <Button onClick={addStop}>Add a stop</Button>
          <span className="text-sm text-muted">Staying in more than one place? Search the whole trip together.</span>
        </div>
      </div>
      )}
      <div className="pair-grid mb-6">
        <Changed field="target_price"><Field label={tour ? "Target price, all flights" : "Target price, round trip"}>
          <Dollars placeholder="Optional" value={trip.target_price} onChange={(target_price) => set({ target_price })} />
        </Field></Changed>
        <Changed field="name"><Field label="Trip name" hint={name ? "Renaming keeps this trip’s history." : undefined}>
          <input className="input" placeholder="e.g. spring-break" value={newName} onChange={(e) => setNewName(e.target.value.toLowerCase().replace(/\s+/g, "-"))} />
        </Field></Changed>
      </div>

      {!tour && <><section className="block-row">
        <h2>When</h2>
        <div className="when">
          <div className="grid min-w-0 gap-4.5">
            <Changed field="date_mode"><div role="group" aria-label="Kind of dates" className="flex flex-wrap gap-2">
              <Pill on={mode === "patterns"} onClick={() => setMode("patterns")}>I’m flexible</Pill>
              <Pill on={mode === "pairs"} onClick={() => { setMode("pairs"); if (!trip.dates.pairs.length) setDates({ pairs: [["", ""]] }); }}>I know my dates</Pill>
            </div></Changed>
            {mode === "patterns" ? (
              <>
                <Changed field="dates.patterns"><Shapes value={trip.dates.patterns} onChange={(patterns) => setDates({ patterns })} /></Changed>
                <div role="group" aria-label="Leave any time between">
                  <span className="label">Leave any time between</span>
                  <div className="grid grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)] items-center gap-x-2.5">
                    <Changed field="dates.start"><input type="date" aria-label="Leave no earlier than" className="input min-w-0" value={trip.dates.start ?? ""} onChange={(e) => setDates({ start: e.target.value || null })} /></Changed>
                    <span>and</span>
                    <Changed field="dates.end"><input type="date" aria-label="Leave no later than" className="input min-w-0" value={trip.dates.end ?? ""} onChange={(e) => setDates({ end: e.target.value || null })} /></Changed>
                  </div>
                  <p className="hint">We compare every trip that leaves between these dates, so you can pick the best one.</p>
                </div>
              </>
            ) : (
              <Changed field="dates.pairs" className="space-y-2.5">
                {trip.dates.pairs.map((p, i) => (
                  <div key={i}>
                    <div className="flex items-end gap-2">
                      <div className="grid min-w-0 flex-1 grid-cols-2 gap-2">
                        <Field label="Leave"><input type="date" className="input min-w-0" value={p[0]} onChange={(e) => setDates({ pairs: trip.dates.pairs.map((x, j) => j === i ? [e.target.value, x[1]] : x) })} /></Field>
                        <Field label="Come home"><input type="date" className="input min-w-0" value={p[1]} min={p[0] || undefined} onChange={(e) => setDates({ pairs: trip.dates.pairs.map((x, j) => j === i ? [x[0], e.target.value] : x) })} /></Field>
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
                hint={holidayHint(trip.dates.extend_through_holidays, preview)}>Stay through long weekends</Check>
              <Link href="/settings#days-off" target="_blank" className="link ml-[26px] text-sm">Change your days off<span aria-hidden> ↗</span><span className="sr-only">, opens a new tab</span></Link>
            </Changed>
            {usesPairs && mode === "patterns" && <p className="text-sm font-medium">Saving as flexible drops the dates you picked.</p>}
          </div>
          <TripDates complete={datesDone} preview={preview} />
        </div>
      </section>

      <section className="block-row">
        <h2 className="!mb-1">Flight times</h2>
        <p className="mb-4 text-sm text-muted">For each flight, limit when it leaves or when it lands, not both. Times are local.</p>
        <div className="flight-times">
          <FlightTime id="outbound" title="Flight there" leg={trip.outbound} onChange={(outbound) => set({ outbound })} />
          <FlightTime id="return" title="Flight home" leg={trip.return} onChange={(leg) => set({ return: leg })} />
        </div>
        <TimeThere where={towns.length ? `in ${list(towns).replace(/ and (?=[^,]*$)/, " or ")}` : "at your destination"} trip={trip} preview={preview} onChange={(min_hours_at_destination) => setPrefs({ min_hours_at_destination })} />
      </section></>}

      {tour && flown.length > 0 && (
        <section className="block-row">
          <h2 className="!mb-1">Flight times</h2>
          <p className="mb-4 text-sm text-muted">Limit when flights leave or when they land, not both. Times are local.</p>
          <div className="flight-times">
            {flown.map(([part, title]) => <FlightTime key={part} id={`tour.${part}`} title={title} leg={tour[part] ?? ANY_TIME} onChange={(leg) => set({ tour: { ...tour, [part]: leg } })} />)}
          </div>
        </section>
      )}

      <section className="block-row flex flex-wrap items-end gap-x-10 gap-y-4">
        <Changed field="prefs.max_stops">
          <h2 className="mb-2.5">{tour ? "Layovers on each flight" : "Stops"}</h2>
          <div role="group" aria-label={tour ? "Layovers" : "Stops"} className="flex flex-wrap gap-2">
            {["Nonstop", "Up to 1", "Up to 2"].map((l, n) => <Pill key={l} on={trip.prefs.max_stops === n} onClick={() => setPrefs({ max_stops: n })}>{l}</Pill>)}
          </div>
        </Changed>
        <Changed field="prefs.carry_on_required" className="pb-1.5">
          <Check checked={trip.prefs.carry_on_required} onChange={(carry_on_required) => setPrefs({ carry_on_required })}>Fare must include a full-size carry-on</Check>
        </Changed>
      </section>

      <section className="block-row">
        <h2 className="!mb-2.5">Search automatically</h2>
        <HowOften label="Search automatically" monitor={trip.monitor} onChange={setMonitor} />
        {scheduled && (
          <Changed field="monitor.times" className="mt-3.5">
            <Choices label="Time of day">
              {WINDOWS.map((w) => <Pill key={w.id} on={part === w} onClick={() => setMonitor({ times: [w.id] })}>{w.label}</Pill>)}
              <Pill on={!part} onClick={() => part && setMonitor({ times: ["07:00"] })}>Exact times</Pill>
            </Choices>
            {!part && <div className="mt-3"><ValueChips type="time" label="Search at" values={trip.monitor.times} onChange={(times) => setMonitor({ times })} /></div>}
          </Changed>
        )}
        <p className="hint !mt-2.5">{!trip.monitor.enabled ? "Search it yourself whenever you like."
          : !runs ? <span className="font-medium text-ink">Add a time, or it won’t run.</span>
          : <>Runs {whenRuns(trip.monitor)}, {trip.monitor.weekday ? `${runs * 4} ${runs > 1 ? "to" : "or"} ${runs * 5} times a month. Price drops in between can be missed` : `about ${runs * 30} times a month`}. {friend
            ? `Each run uses up to ${trip.monitor.max_calls_per_run} of your SerpApi searches, fewer if the month is running short.${part ? "" : " It starts within half an hour after, so everyone’s searches don’t run at once."}`
            : "Searching is free. Checking prices with the airline uses paid searches."}</>}</p>
      </section>

      <h2 className="border-t border-line pt-5 mb-2">More options</h2>
      <div className="rows">
        <Section title="Airlines and travel time" value={limits(trip)}
          fields={["prefs.exclude_carriers", "prefs.max_duration_hours", "outbound.arrive_same_day", "return.arrive_same_day", ...TOUR_FLIGHTS.map(([part]) => `tour.${part}.arrive_same_day`)]}>
          <div className="pair-grid">
            <Changed field="prefs.exclude_carriers"><SkipAirlines label="Airlines to skip" codes={trip.prefs.exclude_carriers} onChange={(exclude_carriers) => setPrefs({ exclude_carriers })} /></Changed>
            <Changed field="prefs.max_duration_hours"><Field label={tour ? "Longest travel time for each flight, in hours" : "Longest travel time each way, in hours"}>
              <input type="number" min={0} step="0.5" placeholder="No limit" className="input" value={trip.prefs.max_duration_hours ?? ""} onChange={(e) => setPrefs({ max_duration_hours: num(e.target.value) })} />
            </Field></Changed>
            {!tour && <><Changed field="outbound.arrive_same_day"><Check checked={trip.outbound.arrive_same_day} onChange={(arrive_same_day) => set({ outbound: { ...trip.outbound, arrive_same_day } })}>Flight there must land the day it leaves</Check></Changed>
            <Changed field="return.arrive_same_day"><Check checked={trip.return.arrive_same_day} onChange={(arrive_same_day) => set({ return: { ...trip.return, arrive_same_day } })}>Flight home must land the day it leaves</Check></Changed></>}
            {tour && flown.map(([part, title]) => (
              <Changed key={part} field={`tour.${part}.arrive_same_day`}><Check checked={!!tour[part]?.arrive_same_day} onChange={(arrive_same_day) => set({ tour: { ...tour, [part]: { ...ANY_TIME, ...tour[part], arrive_same_day } } })}>
                {title} must land the day {part === "between" ? "they leave" : "it leaves"}</Check></Changed>
            ))}
          </div>
        </Section>
        <PriceChecks tour={!!tour} friend={friend} monitor={trip.monitor} scheduled={scheduled} onChange={setMonitor} />
        {(!friend || me?.email_alerts != null) && (
          <Section title="Price alerts" value={!trip.monitor.alerts ? "Off" : friend && !me?.email_alerts ? "Off in your settings" : "On"} fields={["monitor.alerts", "monitor.alert_min_drop"]}>
            <Changed field="monitor.alerts"><Check checked={trip.monitor.alerts} onChange={(alerts) => setMonitor({ alerts })} hint={`${tour ? "For the whole trip, once the airlines confirm every ticket. " : ""}${friend ? "Also when a search or price check fails, at most once a day." : "If a search or price check fails, Discord tells you, at most once a day."}`}>{friend || me?.email_alerts ? "Email me" : "Message me on Discord"} when the {tour ? "total" : "price"} drops</Check></Changed>
            {friend && !me?.email_alerts && <p className="mt-2 text-sm">Your emails are off. Save this trip, then turn them on in <Link href="/settings" className="link">Settings</Link>.</p>}
            <Changed field="monitor.alert_min_drop" className="mt-3.5 max-w-xs"><Field label={`Same flight${tour ? "s" : ""} again only after ${tour ? "they drop" : "it drops"} by another`}><Dollars value={trip.monitor.alert_min_drop} onChange={(v) => setMonitor({ alert_min_drop: v ?? 0 })} /></Field></Changed>
          </Section>
        )}
        {!tour && <><Section title="How trips are ranked" value={`Day off $${trip.prefs.pto_day_cost}, extra day there $${trip.prefs.extra_day_value}`} fields={["prefs.pto_day_cost", "prefs.extra_day_value"]}>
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
        </Section></>}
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
        {replaces && <p className="w-full border-b border-line pb-2.5 text-sm">Saving replaces this trip’s dates{watching > 0 && ` and its ${plural(watching, "watched flight")}`} for good. To keep them, make a new trip instead.</p>}
        <div className="min-w-0 flex-1 sm:basis-60">
          <p className="font-medium">{tour ? list(tour.places.map((p) => cityOf(cities, codesOf(p.place)[0])?.name ?? (either(p.place) || "?"))) : `${either(trip.origin) || "?"} to ${either(trip.destination) || "?"}`}{trip.target_price ? `, target $${trip.target_price}` : ""}</p>
          <p className="text-sm text-muted max-sm:line-clamp-2">{missing.length ? `Still needed: ${missing.join(", ")}` : tour ? retry ? "Couldn’t check these stops" : tourSummary(plan, friend) : summary(trip, preview, oneWay)}</p>
        </div>
        <div className="flex gap-2">
          <Button className="max-sm:hidden" onClick={() => router.back()}>Cancel</Button>
          <Button kind="go" disabled={saving || (tour ? missing.length > 0 || !bookable : reversed || both.length > 0 || !newName || !trip.origin || !trip.destination)} onClick={save}>{saving ? "Saving…" : "Save trip"}</Button>
        </div>
      </div>
    </div>
    <TripAssistant open={chatOpen} onClose={closeChat} form={form} live={live} editing={savedName} ready={ready}
      left={ai?.left_percent ?? null} onLeft={(left_percent) => setAi({ available: true, left_percent })}
      onAnswer={(next, changes) => { if (changes.length) applyForm(next); setLastChanges(changes); }} onUndo={applyForm} />
    </div>
    </ChangesContext>
  );
}

function tourSummary(plan: TourPlan | null, friend: boolean): string {
  if (!plan) return "Checking your stops…";
  if (plan.problem) return "These stops can’t be searched yet";
  if (!plan.searches) return "Nothing to search. The dates may have passed, or you’re getting everywhere yourself.";
  const n = friend ? plan.paid! : plan.searches;
  return `${n} ${friend ? "paid" : "free"} ${n === 1 ? "search" : "searches"}${plan.plans! > 1 ? `, comparing ${plan.plans} plans` : ""}.${
    plan.searches > 40 ? " That’s a lot at once, so some may fail. More nights in each place, a fixed order or fixed days take fewer." : ""}`;
}

function summary(trip: Trip, { trips }: DatePreview, oneWay: number): string {
  const limit = (name: string, l: Trip["outbound"]) => {
    const parts = [l.depart_between && `leaves ${windowText(l.depart_between)}`, l.arrive_between && `lands ${windowText(l.arrive_between)}`].filter(Boolean);
    return parts.length ? `${name} ${parts.join(" and ")}` : null;
  };
  const stay = trip.prefs.min_hours_at_destination;
  return [
    trips?.length ? plural(trips.length, "trip") : trips && !oneWay ? "no matching trips" : null,
    oneWay ? plural(oneWay, "one-way date") : null,
    stopsRule(trip.prefs.max_stops).toLowerCase(),
    limit("flight there", trip.outbound), limit("flight home", trip.return),
    stay && `at least ${plural(stay, "hour")} there`,
    trip.monitor.enabled ? `searched ${everyText(trip.monitor.weekday)}` : "searched when you ask",
  ].filter(Boolean).join(", ");
}

function limits({ prefs, outbound, return: back, tour }: Trip): string {
  const flights = tour ? TOUR_FLIGHTS.map(([part]) => tour[part]) : [outbound, back];
  return [
    prefs.exclude_carriers.length ? `Skip ${show("prefs.exclude_carriers", prefs.exclude_carriers)}` : null,
    prefs.max_duration_hours ? `up to ${prefs.max_duration_hours} h` : null,
    flights.some((l) => l?.arrive_same_day) ? "lands the same day" : null,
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
      <Choices label="Days away, pick any">
        {[...SHAPES, ...value.filter((p) => !SHAPES.some(is(p)))].map((p) => {
          const on = value.some(is(p));
          return <Pill key={p.depart + p.return} on={on} onClick={() => (on ? onChange(value.filter((x) => !is(p)(x))) : add(p))}>{cap(p.depart)} to {cap(p.return)}</Pill>;
        })}
        <Pill on={!!other} onClick={() => setOther(other ? null : { depart: "wed", return: "sun" })}>Other days</Pill>
      </Choices>
      {other && (
        <div className="flex items-end gap-2">
          {days("depart", "Leave on")}{days("return", "Come home on")}
          <Button onClick={() => { add(other); setOther(null); }}>Add</Button>
        </div>
      )}
    </div>
  );
}

/** Names the holidays the list really searches, so nothing is claimed for dates without one. */
function holidayHint(on: boolean, { trips }: DatePreview): string {
  if (!on) return "Coming home on a holiday isn’t searched unless you pick that day yourself.";
  const names = [...new Set((trips ?? []).map((t) => t.long_weekend).filter((n): n is string => !!n && n !== "Long weekend"))];
  const own = names.includes("Day off"), days = names.filter((n) => n !== "Day off").concat(own ? ["your own days off"] : []);
  return `${days.length ? `Also searches coming home at the end of the long weekend for ${list(days)}.` : "If you’d come home just before a holiday, also searches coming home on it."} We assume you have public holidays off.`;
}

/** Settings that only automatic searches use. The others also apply when a search is started by hand. */
const SCHEDULE = ["monitor.times", "monitor.recheck_after_days", "monitor.recheck_price_move"];

const CHECKS = [0, 1, 3, 5];

function PriceChecks({ tour, monitor: m, scheduled, friend, onChange }: { tour: boolean; monitor: Trip["monitor"]; scheduled: boolean; friend: boolean; onChange: (patch: Partial<Trip["monitor"]>) => void }) {
  const [typing, setTyping] = useState(false);
  const exact = typing || !CHECKS.includes(m.verify_top), value = m.verify_top ? tour ? "The cheapest plan" : `The best ${m.verify_top}` : "Off";
  const count = (key: "verify_top" | "max_calls_per_run" | "recheck_after_days", label: string, hint?: string, max?: number) => (
    <Field label={label} hint={hint}>
      <input type="number" min={0} max={max} step={key === "recheck_after_days" ? 0.5 : 1} className="input" value={m[key]} onChange={(e) => onChange({ [key]: Number(e.target.value) })} />
    </Field>
  );
  const limits = ["monitor.max_calls_per_run", "monitor.recheck_after_days", "monitor.recheck_price_move"];
  return (
    <Section title="Check prices with the airline" value={value} fields={["monitor.verify_top", ...limits]}>
      <p className="mb-3.5 max-w-[66ch] text-muted">Search prices can be out of date or come from a travel site. A price check finds out who really sells the flight, what the airline charges, and whether a carry-on is included. {tour ? "Each flight in the plan uses 2 of your paid searches." : "Each check uses 2 to 4 of your paid searches."}</p>
      <Changed field="monitor.verify_top">
        <Choices label="After each search, check">
          {tour ? <><Pill on={!m.verify_top} onClick={() => onChange({ verify_top: 0 })}>None</Pill><Pill on={m.verify_top > 0} onClick={() => onChange({ verify_top: m.verify_top || 3 })}>The cheapest plan</Pill></> : CHECKS.map((n) => <Pill key={n} on={!exact && m.verify_top === n} onClick={() => { setTyping(false); onChange({ verify_top: n }); }}>{n ? `The best ${n}` : "None"}</Pill>)}
          {!tour && <Pill on={exact} onClick={() => setTyping(true)}>Other</Pill>}
        </Choices>
        {!tour && exact && <div className="mt-3 max-w-xs">{count("verify_top", "How many of the best options, up to 10", undefined, 10)}</div>}
      </Changed>
      <div className="rows mt-4">
        <Section title="Limits on paid searches" value={`Up to ${m.max_calls_per_run} a run`} fields={limits}>
          <div className="pair-grid">
            <Changed field="monitor.max_calls_per_run">{count("max_calls_per_run", "Most paid searches per run", friend ? tour ? "Each flight and day takes 1, and checking a flight’s price 2. Automatic searches may get fewer, so the month’s searches last." : "Each day you could leave or return takes 1, a round trip 2, and checking a price 2 to 4. Automatic searches may get fewer, so the month’s searches last." : "Automatic searches may get fewer, so the month’s searches last.")}</Changed>
            {scheduled && <Changed field="monitor.recheck_after_days">{count("recheck_after_days", "Check the same flight again after, in days", "Automatic searches reuse the last check until then.")}</Changed>}
            {scheduled && <Changed field="monitor.recheck_price_move"><Field label="Or sooner if its price moves by" hint="New options and failed checks are always checked."><Dollars value={m.recheck_price_move} onChange={(v) => onChange({ recheck_price_move: v ?? 0 })} /></Field></Changed>}
          </div>
        </Section>
      </div>
    </Section>
  );
}
