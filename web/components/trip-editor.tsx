"use client";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { AirportPicker, useCities } from "@/components/airport-picker";
import { Changed, ChangesContext, ChangeStrip, jumpTo } from "@/components/changed";
import { FlightTime, TimeThere } from "@/components/flight-times";
import { HowOften } from "@/components/how-often";
import { AirlineChips, Check, Dollars, Remove, Section, ValueChips } from "@/components/form-controls";
import { FlexibleDates } from "@/components/flexible-dates";
import { Button, Choices, Field, Pill } from "@/components/kit";
import { bestOf, PriceCalendar, tripKey } from "@/components/price-calendar";
import { emptyPlace, StopsEditor, typed, useTourPlan } from "@/components/stops-editor";
import { Invitation, TripAssistant } from "@/components/trip-assistant";
import { DatePreview, FlexBox, TripDates, useTripDates } from "@/components/trip-dates";
import { cityOf, codesOf, either } from "@/lib/airports";
import { api, AssistantStatus, Estimates, FlexTrip, problems, TourPlan, Trip } from "@/lib/api";
import { day, exactMoney, list, grouped, nights, plural, windowText } from "@/lib/format";
import { paidSearches } from "@/lib/jobs";
import { useMe } from "@/lib/me";
import { morph } from "@/lib/morph";
import { activeDates, ANY_TIME, Change, DateMode, flexOf, FormState, inForm, show, toForm, TOUR_FLIGHTS } from "@/lib/trip-fields";
import { everyText, whenRuns, WINDOWS, windowOf } from "@/lib/search-times";
import { stopsName, stopsRule } from "@/lib/trips";

type Weights = Pick<Trip["prefs"], "pto_day_cost" | "extra_day_value">;
const WEIGHED = 21;  // nights. Longer stays start out ranked by price alone
const LONG = 31;  // nights. Over this the free search lists too few round trips (dates.LONG_NIGHTS)
const isLong = ([a, b]: string[]) => !!a && !!b && nights({ depart: a, ret: b }) > LONG;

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
    const open = (t: Trip) => { const f = toForm(t); setTrip(f.trip); setMode(f.mode); return f.trip; };
    if (!name) api<{ new_trip: Trip }>("/api/settings/defaults").then((r) => open(r.new_trip)).catch(() => open(blank()));
    if (name) api<Trip>(`/api/trips/${encodeURIComponent(name)}`).then((t) => {
      const asked = open(t);
      if (t.dates.flex?.estimate && !t.tour) api<Estimates | null>(`/api/trips/${encodeURIComponent(name)}/price-estimates`)
        .then((got) => got && setGuided({ got, asked: estimateKey(asked) })).catch(() => {});  // the form works without: they can be asked for again
    }).catch(() => setErrors(["This trip couldn’t be loaded. It may have been renamed or deleted."]));
  }, [name]);

  // Price estimates, what they were asked about, and what happened while choosing from them.
  const [guided, setGuided] = useState<{ got: Estimates; asked: string } | null>(null);
  const [loading, setLoading] = useState(false), [guideProblem, setGuideProblem] = useState<string | null>(null), [note, setNote] = useState<string | null>(null);
  const weights = useRef<Weights | null>(null);  // what a day off was worth before a very long stay turned it off
  const kinds = useRef<Record<string, Pick<Trip, "outbound_dates" | "inbound_dates"> & { pairs: [string, string][] }>>({});  // the dates of the other kind of trip, to come back to

  const loaded = !!trip;
  useEffect(() => { if (loaded && at) jumpTo(at); }, [loaded, at]);

  const form: FormState | null = trip && { ...trip, name: newName, date_mode: mode };
  const dates = form && activeDates(form);
  const pairs = (dates?.dates.pairs ?? []).filter(([a, b]) => a && b && a <= b);
  const flexible = mode === "patterns", one = !!trip && flexOf(trip).one_way;
  const picks: FlexTrip[] = !dates ? [] : one ? dates.outbound_dates.map((depart) => ({ depart, ret: null })) : pairs.map(([depart, ret]) => ({ depart, ret }));
  const preview = useTripDates(!dates || trip?.tour ? null : flexible ? dates.dates : pairs.length && !one ? { ...dates.dates, pairs } : null, picks.map((t) => [t.depart, t.ret ?? t.depart]));

  const { plan, retry, stays } = useTourPlan(trip?.origin ?? "", trip?.tour ?? null);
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

  const flex = flexOf(trip), weekends = !one && !flex.nights, known = flexible ? preview.plan ?? preview.was : null;
  const guide = guided?.got ?? null, stale = !!guided && guided.asked !== estimateKey(trip);
  const datesDone = flexible ? !known?.problem : picks.length > 0;
  const exactTrips = flexible ? [] : picks;
  // What each search looks at. With too many dates and nothing chosen yet, the first search chooses.
  const searched: FlexTrip[] | null = !flexible ? picks : known?.direct ? known.trips ?? [] : picks.length ? picks : null;
  const perRun = searched ? paidFor(searched, friend) : (flex.nights?.[1] ?? 0) > LONG ? 2 * (known?.automatic ?? 0) : 0;
  const refresh = known && !known.direct ? known.estimate_paid : 0;
  const weighs = trip.prefs.pto_day_cost > 0 || trip.prefs.extra_day_value > 0;
  /** With or without days off and time there in the ranking. Turned on again, they are worth what they were. */
  const weigh = (on: boolean): Weights => {
    if (!on && weighs) weights.current = { pto_day_cost: trip.prefs.pto_day_cost, extra_day_value: trip.prefs.extra_day_value };
    const { pto_day_cost, extra_day_value } = blank().prefs;
    return on ? weights.current ?? { pto_day_cost, extra_day_value } : { pto_day_cost: 0, extra_day_value: 0 };
  };
  const veryLong = (n?: [number, number] | null) => (n?.[1] ?? 0) > WEIGHED;
  const weighed = veryLong(flex.nights) && !weighs ? { ...trip.prefs, ...weigh(true) } : trip.prefs;  // for another kind of dates
  const best = guide && known ? bestOf(guide.prices, trip.prefs, known.automatic) : [];

  const chosenIn = (t: Trip, list: FlexTrip[]): Trip => (one ? { ...t, outbound_dates: list.map((p) => p.depart).sort() }
    : { ...t, dates: { ...t.dates, pairs: list.map((p): [string, string] => [p.depart, p.ret!]).sort((a, b) => a.join().localeCompare(b.join())) } });
  const setPicks = (list: FlexTrip[]) => setTrip(chosenIn(trip, list));
  const toggle = (t: Estimates["prices"][number]) => {
    const key = tripKey(t), most = known?.cap ?? 0, price = new Map(guide?.prices.map((p) => [tripKey(p), p.price ?? 0]));
    setNote(null);
    if (picks.some((p) => tripKey(p) === key)) return setPicks(picks.filter((p) => tripKey(p) !== key));
    if (picks.length < most) return setPicks([...picks, t]);
    const ours = new Set(best.map(tripKey)), priciest = picks.filter((p) => ours.has(tripKey(p))).sort((a, b) => price.get(tripKey(b))! - price.get(tripKey(a))!)[0];
    if (!priciest) return setNote(`You can search up to ${plural(most, one ? "day" : "trip")}. Remove one to add ${day(t.depart)}.`);
    setPicks([...picks.filter((p) => p !== priciest), t]);
    setNote(`Added ${day(t.depart)} in place of ${day(priciest.depart)}, the priciest we had picked for you.`);
  };
  const loadEstimates = async () => {
    if (!trip.origin || !trip.destination) return setGuideProblem("Choose where from and where to first.");
    const asked = estimateKey(trip), before = new Set(best.map(tripKey));
    setLoading(true); setGuideProblem(null); setNote(null);
    try {
      const got = await api<Estimates>("/api/price-estimates", { method: "POST", body: JSON.stringify(toSave(savedName ?? "")) });
      const listed = new Set(got.prices.map(tripKey)), mine = picks.filter((p) => !before.has(tripKey(p)) && listed.has(tripKey(p)));  // chosen by hand, so kept
      const added = bestOf(got.prices, trip.prefs, known?.automatic ?? 0).filter((p) => !mine.some((m) => tripKey(m) === tripKey(p))).slice(0, Math.max(0, (known?.automatic ?? 0) - mine.length));
      setGuided({ got, asked });
      setTrip((now) => now && (estimateKey(now) === asked ? chosenIn(now, [...mine, ...added]) : now));
    } catch (e) { setGuideProblem(problems(e)[0]); } finally { setLoading(false); }
  };
  const setOne = (next: boolean) => {
    if (next === one) return;
    kinds.current[String(one)] = { pairs: trip.dates.pairs, outbound_dates: trip.outbound_dates, inbound_dates: trip.inbound_dates };
    const { pairs: kept, ...days } = kinds.current[String(next)] ?? { outbound_dates: next && !flexible ? trip.dates.pairs.map(([a]) => a) : [], inbound_dates: [], pairs: !next && !flexible ? trip.outbound_dates.map((d): [string, string] => [d, ""]) : [] };
    const empty = !flexible && (next ? !days.outbound_dates.length && { outbound_dates: [""] } : !kept.length && { pairs: [["", ""]] as [string, string][] });
    const { pairs: row, ...first } = { pairs: kept, ...days, ...empty };
    set({ ...first, dates: { ...trip.dates, pairs: row, flex: { ...flex, one_way: next, around: next ? null : flex.around } } });  // a holiday goes with a length of stay
  };
  /** Long trips cost paid searches every time, so they start out searched once a week. */
  const changeDates = (patch: Partial<Trip["dates"]>) => {
    const long = (n?: [number, number] | null) => (n?.[1] ?? 0) > LONG, weekly = !friend && trip.monitor.enabled && !trip.monitor.weekday && long(patch.flex?.nights) && !long(flex.nights);
    const goes = veryLong(patch.flex?.nights), switches = !!patch.flex?.nights && goes !== veryLong(flex.nights) && goes === weighs;  // days off hardly decide between very long stays
    const fixed = patch.flex?.nights && trip.prefs.min_hours_at_destination != null;  // a length of stay already says how long
    set({ dates: { ...trip.dates, ...patch }, ...((fixed || switches) && { prefs: { ...trip.prefs, ...(fixed && { min_hours_at_destination: null }), ...(switches && weigh(!goes)) } }), ...(weekly && { monitor: { ...trip.monitor, weekday: "tue" } }) });
  };

  const highlighted = lastChanges.filter((c) => inForm(form, c));
  const reversed = !flexible && dates.dates.pairs.some(([a, b]) => a && b && b < a);
  const oneWay = one ? 0 : dates.outbound_dates.length + dates.inbound_dates.length;  // beside round trips
  const nonePicked = flexible && !!guide && !stale && !!known && !known.problem && !known.direct && !picks.length;
  const tour = trip.tour ?? null, bookable = !!plan && !plan.problem;
  // Only flights that are searched have times. In any order, any of the stops can be the first.
  const flying = tour?.places.map((p) => p.by === "fly") ?? [];
  const flown = tour ? TOUR_FLIGHTS.filter(([part]) => part === "home" ? tour.home_by === "fly" : part === "there" ? flying[0] || (tour.any_order && flying.some(Boolean)) : flying.slice(tour.any_order ? 0 : 1).some(Boolean)) : [];
  const homes = codesOf(trip.origin), both = tour ? [] : homes.filter((c) => codesOf(trip.destination).includes(c));
  const stops = tour ? tour.places.map((p) => cityOf(cities, codesOf(p.place)[0])?.name ?? (either(p.place) || "?")) : [];
  const towns = [...new Set(codesOf(trip.destination).map((c) => cityOf(cities, c)?.name ?? c))];
  const missing = tour ? [!trip.origin && "where from", tour.places.some((p) => !p.place) && "a city for every stop", !(typed(tour.leave) && typed(tour.back)) && "the days you leave and fly home", !newName && "a trip name"].filter((m) => m !== false)
    : [!trip.origin && "where from", !trip.destination && "where to", both.length > 0 && `different airports to leave from and go to (${both.join(", ")} is in both)`, !newName && "a trip name", reversed ? "a return date after you leave" : !datesDone && !oneWay ? "dates" : nonePicked && `at least one ${one ? "day" : "trip"} to search`].filter((m) => m !== false);
  const ready = !missing.length;
  const only = trip.prefs.only_carriers ?? [];
  const part = windowOf(trip.monitor.times);
  const runs = trip.monitor.times.filter(Boolean).length;
  const daily = 30 * runs * perRun + 5 * refresh, eachWeek = runs * perRun + refresh;
  const monthly = trip.monitor.weekday ? `about ${4 * eachWeek} to ${paidSearches(5 * eachWeek)}` : `up to about ${paidSearches(daily)}`;
  const scheduled = trip.monitor.enabled || highlighted.some((c) => SCHEDULE.includes(c.field));

  // What a saved trip with one stop has that a list of stops replaces. Still here until it is saved.
  const watching = trip.watch.length, replaces = !!tour && !!savedName && !!(trip.dates.pairs.length || trip.dates.patterns.length || oneWay || watching);

  function toSave(name: string): Trip {
    return {
      ...trip!, ...dates!, name,
      ...(tour ? { destination: tour.places[0].place, dates: { ...dates!.dates, flex: null } }
        : one && { return: ANY_TIME, prefs: { ...trip!.prefs, min_hours_at_destination: null } }),  // nothing of the way home
      monitor: { ...trip!.monitor, times: trip!.monitor.times.filter(Boolean) },
    };
  }

  const addStop = () => {
    const [leave, back] = pairs[0] ?? ["", ""];
    morph(() => set({ tour: { leave, back, flex_days: 0, any_order: false, home_by: "fly", places: [{ ...emptyPlace, place: trip.destination }, emptyPlace],
      there: trip.outbound, between: ANY_TIME, home: trip.return } }));
  };

  const save = async () => {
    setSaving(true); setErrors([]);
    const target = (newName || trip.name).trim().toLowerCase().replace(/\s+/g, "-"), body = toSave(target);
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
        <StopsEditor origin={trip.origin} tour={tour} plan={plan} stays={stays} retry={retry} friend={friend} cities={cities} homeRule={homeRule} onOrigin={(origin) => set({ origin })} onChange={(tour) => set({ tour })}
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
        <Changed field="target_price"><Field label={`Target price, ${tour ? "all flights" : one ? "one way" : "round trip"}`}>
          <Dollars placeholder="Optional" value={trip.target_price} onChange={(target_price) => set({ target_price })} />
        </Field></Changed>
        <Changed field="name"><Field label="Trip name" hint={name ? "Renaming keeps this trip’s history." : undefined}>
          <input className="input" maxLength={80} placeholder="e.g. spring-break" value={newName} onChange={(e) => setNewName(e.target.value.toLowerCase().replace(/\s+/g, "-"))} />
        </Field></Changed>
      </div>

      {!tour && <><section className="block-row">
        <h2>When</h2>
        <div className="mb-6 flex flex-wrap gap-x-6 gap-y-3">
          <Changed field="dates.flex.one_way"><div role="group" aria-label="Kind of trip" className="flex flex-wrap gap-2">
            <Pill on={!one} onClick={() => setOne(false)}>Round trip</Pill><Pill on={one} onClick={() => setOne(true)}>One way</Pill>
          </div></Changed>
          <Changed field="date_mode"><div role="group" aria-label="Kind of dates" className="flex flex-wrap gap-2">
            <Pill on={flexible} onClick={() => setMode("patterns")}>I’m flexible</Pill>
            <Pill on={!flexible} onClick={() => { setMode("pairs"); set({ prefs: weighed, ...(one ? !trip.outbound_dates.length && { outbound_dates: [""] } : !trip.dates.pairs.length && { dates: { ...trip.dates, pairs: [["", ""]] } }) }); }}>I know my dates</Pill>
          </div></Changed>
        </div>
        <div className="when">
          <div className="grid min-w-0 gap-4.5">
            {flexible ? (
              <FlexibleDates dates={trip.dates} plan={known} onChange={changeDates} onWeekends={() => set({ dates: { ...trip.dates, patterns: trip.dates.patterns.length ? trip.dates.patterns : [{ depart: "fri", return: "sun" }], flex: { ...flex, nights: null, around: null, leave_on: [], home_on: [] } }, prefs: weighed })}
                holidays={<Changed field="dates.extend_through_holidays">
                  <Check checked={trip.dates.extend_through_holidays} onChange={(extend_through_holidays) => setDates({ extend_through_holidays })}
                    hint={holidayHint(trip.dates.extend_through_holidays, preview)}>Stay through long weekends</Check>
                  <Link href="/settings#days-off" target="_blank" className="link ml-[26px] text-sm">Change your days off<span aria-hidden> ↗</span><span className="sr-only">, opens a new tab</span></Link>
                </Changed>} />
            ) : one ? (
              <Changed field="outbound_dates" className="max-w-xs space-y-2.5">
                {trip.outbound_dates.map((d, i) => (
                  <div key={i} className="flex items-end gap-2">
                    <div className="min-w-0 flex-1"><Field label="Leave"><input type="date" className="input min-w-0" value={d} onChange={(e) => set({ outbound_dates: trip.outbound_dates.map((x, j) => j === i ? e.target.value : x) })} /></Field></div>
                    <Remove label={`Remove day ${i + 1}`} onClick={() => set({ outbound_dates: trip.outbound_dates.filter((_, j) => j !== i) })} />
                  </div>
                ))}
                <Button onClick={() => set({ outbound_dates: [...trip.outbound_dates, ""] })}>Add another day</Button>
              </Changed>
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
                    {!friend && isLong(p) && <p className="hint">Over {LONG} nights, so the round trip uses 2 paid searches.</p>}
                  </div>
                ))}
                <Button onClick={() => setDates({ pairs: [...trip.dates.pairs, ["", ""]] })}>Add another trip</Button>
              </Changed>
            )}
          </div>
          {flexible ? <FlexBox preview={preview} one={one} weekends={weekends} friend={friend} estimates={!!guide} stale={stale} loading={loading} problem={guideProblem} kept={known?.chosen.length ?? 0} weighs={weighs && !one} onLoad={loadEstimates}
              onAll={(all) => set({ dates: { ...trip.dates, flex: { ...flex, all } }, ...(all && { monitor: { ...trip.monitor, max_calls_per_run: Math.max(trip.monitor.max_calls_per_run, known?.all_paid ?? 0) } }) })} />
            : <TripDates complete={datesDone} preview={one ? oneWayPreview(trip.outbound_dates) : preview} paid={paidFor(exactTrips, friend)} />}
        </div>
        {known && !known.problem && !known.direct && flexible && (guide || loading) && (
          <PriceCalendar estimates={guide} plan={known} months={monthsOf(trip)} one={one} weekends={weekends} picks={picks} auto={best.map(tripKey)} weights={trip.prefs} note={note} stale={stale && !loading} loading={loading}
            runs={paidFor(picks, friend) ? `Searching these takes up to ${paidSearches(paidFor(picks, friend))}${friend ? " from your SerpApi key" : `. Trips over ${LONG} nights need them, because the free search misses most airlines`}.` : "Searching these for real flights is free."}
            onToggle={toggle} onCheapest={() => { setNote(null); setPicks(best); }} />
        )}
      </section>

      <section className="block-row">
        <h2 className="!mb-1">Flight times</h2>
        <p className="mb-4 text-sm text-muted">{one ? "Limit" : "For each flight, limit"} when it leaves or when it lands, not both. Times are local.</p>
        <div className="flight-times">
          <FlightTime id="outbound" title={one ? "Your flight" : "Flight there"} leg={trip.outbound} onChange={(outbound) => set({ outbound })} />
          {!one && <FlightTime id="return" title="Flight home" leg={trip.return} onChange={(leg) => set({ return: leg })} />}
        </div>
        {!one && (!flexible || weekends) && <TimeThere where={towns.length ? `in ${list(towns).replace(/ and (?=[^,]*$)/, " or ")}` : "at your destination"} trip={trip} preview={preview} onChange={(min_hours_at_destination) => setPrefs({ min_hours_at_destination })} />}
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
        <h2>Airlines</h2>
        <div className="pair-grid">
          <Changed field="prefs.only_carriers"><AirlineChips label="Only fly" placeholder="Any airline" hint="Includes partner flights sold under their flight numbers."
            codes={only} onChange={(codes) => setPrefs({ only_carriers: codes, exclude_carriers: trip.prefs.exclude_carriers.filter((c) => !codes.includes(c)) })} /></Changed>
          <Changed field="prefs.exclude_carriers"><AirlineChips label="Never fly" placeholder="e.g. Frontier" hint="Leaves out every flight that uses them."
            codes={trip.prefs.exclude_carriers} onChange={(exclude_carriers) => setPrefs({ exclude_carriers, only_carriers: only.filter((c) => !exclude_carriers.includes(c)) })} /></Changed>
        </div>
        {tour && only.length > 0 && <p className="mt-3 text-sm">Every flight of the trip must be on {only.length > 1 ? "these airlines" : "this airline"}. Short flights between your stops may not have {only.length > 1 ? "them" : "it"}.</p>}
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
            : !tour && perRun + refresh > 0 ? `That takes ${monthly} a month${refresh ? ", with new estimates once a week" : ""}. Checking prices with the airline is extra.`
              : "Searching is free. Checking prices with the airline uses paid searches."}</>}</p>
        {!tour && !friend && !trip.monitor.weekday && trip.monitor.enabled && daily > 150 && <p className="mt-2 font-medium">That’s most or all of a 250-search month. Every week is a better fit for this trip.</p>}
      </section>

      <h2 className="border-t border-line pt-5 mb-2">More options</h2>
      <div className="rows">
        <Section title="Travel time" value={limits(trip)}
          fields={["prefs.max_duration_hours", "outbound.arrive_same_day", "return.arrive_same_day", ...TOUR_FLIGHTS.map(([part]) => `tour.${part}.arrive_same_day`)]}>
          <div className="pair-grid">
            <Changed field="prefs.max_duration_hours"><Field label={tour ? "Longest travel time for each flight, in hours" : one ? "Longest travel time, in hours" : "Longest travel time each way, in hours"}>
              <input type="number" min={0} step="0.5" placeholder="No limit" className="input" value={trip.prefs.max_duration_hours ?? ""} onChange={(e) => setPrefs({ max_duration_hours: num(e.target.value) })} />
            </Field></Changed>
            {!tour && <><Changed field="outbound.arrive_same_day"><Check checked={trip.outbound.arrive_same_day} onChange={(arrive_same_day) => set({ outbound: { ...trip.outbound, arrive_same_day } })}>{one ? "It" : "Flight there"} must land the day it leaves</Check></Changed>
            {!one && <Changed field="return.arrive_same_day"><Check checked={trip.return.arrive_same_day} onChange={(arrive_same_day) => set({ return: { ...trip.return, arrive_same_day } })}>Flight home must land the day it leaves</Check></Changed>}</>}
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
        {!tour && !one && <Section title="How trips are ranked" value={weighs ? `Day off ${exactMoney(trip.prefs.pto_day_cost)}, extra day there ${exactMoney(trip.prefs.extra_day_value)}` : "By price alone"} fields={["prefs.pto_day_cost", "prefs.extra_day_value"]}>
          <div className="mb-3.5"><Check checked={weighs} onChange={(on) => setPrefs(weigh(on))}>Count days off work and time there</Check></div>
          {weighs && <div className="pair-grid">
            <Changed field="prefs.pto_day_cost"><Field label="A day off work costs me" hint="Weekends and holidays are free.">
              <Dollars value={trip.prefs.pto_day_cost} onChange={(v) => setPrefs({ pto_day_cost: v ?? 0 })} />
            </Field></Changed>
            <Changed field="prefs.extra_day_value"><Field label="An extra day there is worth" hint="How much more you’d pay to stay 24 hours longer.">
              <Dollars value={trip.prefs.extra_day_value} onChange={(v) => setPrefs({ extra_day_value: v ?? 0 })} />
            </Field></Changed>
          </div>}
          <p className="hint !mt-3">
            {weighs ? `Lowest total first: the fare, plus ${exactMoney(trip.prefs.pto_day_cost)} for each day off work, minus ${exactMoney(trip.prefs.extra_day_value)} for each full day there.` : "Lowest fare first."}
          </p>
        </Section>}
        {!tour && <><Section title="Dates to skip" value={trip.dates.exclude_dates.some(Boolean) ? show("exclude_dates", trip.dates.exclude_dates.filter(Boolean)) : "None"} fields={["dates.exclude_dates"]}>
          <p className="mb-2.5 text-sm text-muted">Never leave or return on these days.</p>
          <Changed field="dates.exclude_dates"><ValueChips type="date" label="Dates to skip" values={trip.dates.exclude_dates} onChange={(exclude_dates) => setDates({ exclude_dates })} /></Changed>
        </Section>
        {!one && <Section title="One-way flights" value={oneWay ? plural(oneWay, "date") : "None"} fields={["outbound_dates", "inbound_dates"]}>
          <p className="mb-3 text-sm text-muted">Also search these days one way, for when you have another way there or back.</p>
          <div className="pair-grid">
            <Changed field="outbound_dates"><span className="label">Going to {either(trip.destination) || "?"}</span>
              <ValueChips type="date" label="One-way dates going" values={trip.outbound_dates ?? []} onChange={(outbound_dates) => set({ outbound_dates })} /></Changed>
            <Changed field="inbound_dates"><span className="label">Coming back to {either(trip.origin) || "?"}</span>
              <ValueChips type="date" label="One-way dates coming back" values={trip.inbound_dates ?? []} onChange={(inbound_dates) => set({ inbound_dates })} /></Changed>
          </div>
        </Section>}</>}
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
          <p className="font-medium">{tour ? <><span className="max-sm:hidden">{list(stops)}</span><span className="sm:hidden">{stopsName(stops)}</span></> : `${either(trip.origin) || "?"} to ${either(trip.destination) || "?"}`}{trip.target_price ? `, target ${exactMoney(trip.target_price)}` : ""}</p>
          <p className="text-sm text-muted max-sm:line-clamp-2">{missing.length ? `Still needed: ${missing.join(", ")}` : tour ? retry ? "Couldn’t check these stops" : tourSummary(plan, friend) : summary(trip, searched && !flexible ? preview.trips?.length ?? searched.length : searched?.length ?? null, one, oneWay)}</p>
        </div>
        <div className="flex gap-2">
          <Button className="max-sm:hidden" onClick={() => router.back()}>Cancel</Button>
          <Button kind="go" disabled={saving || (tour ? missing.length > 0 || !bookable : reversed || both.length > 0 || nonePicked || loading || !newName || !trip.origin || !trip.destination)} onClick={save}>{saving ? "Saving…" : "Save trip"}</Button>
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
  return `${grouped(n)} ${friend ? "paid" : "free"} ${n === 1 ? "search" : "searches"}${plan.plans! > 1 ? `, comparing ${grouped(plan.plans!)} plans` : ""}.${
    plan.searches > 40 ? " That’s a lot at once, so some may fail. More nights in each place, a fixed order or fixed days take fewer." : ""}`;
}

/** Everything about a trip that its price estimates depend on. */
function estimateKey({ origin, destination, dates, prefs, outbound, return: back }: Trip): string {
  const { one_way, nights, months, around, leave_on, home_on, skip_weeks } = flexOf({ dates } as Trip), weekends = !one_way && !nights;
  return JSON.stringify([origin, destination, one_way, !one_way && nights, months, months.length ? null : around ?? [dates.start, dates.end], leave_on, !one_way && home_on, weekends && [dates.patterns, skip_weeks, dates.extend_through_holidays],
    dates.exclude_dates.filter(Boolean), prefs.max_stops, prefs.only_carriers ?? [], prefs.exclude_carriers, outbound.depart_between, outbound.arrive_between, !one_way && [back.depart_between, back.arrive_between]]);
}

/** Paid searches to look at these, like `paid_searches` in flexible.py. The owner pays only for round trips over 31 nights. */
function paidFor(trips: FlexTrip[], friend: boolean): number {
  const round = trips.filter((t) => t.ret);
  return friend ? new Set(trips.map((t) => t.depart)).size + new Set(round.map((t) => t.ret)).size + 2 * round.length : 2 * round.filter((t) => isLong([t.depart, t.ret!])).length;
}

/** The months someone could leave in, to draw the calendar while its prices load. */
function monthsOf({ dates }: Trip): string[] {
  const { months, around, nights: stay } = flexOf({ dates } as Trip);
  if (around && stay) return [...new Set([stay[1], 1].map((n) => new Date(Date.parse(`${around}T12:00:00Z`) - n * 864e5).toISOString().slice(0, 7)))];
  if (months.length || !dates.start || !dates.end) return months;
  const [y, m] = dates.start.split("-").map(Number), out: string[] = [];
  for (let i = 0; i < 7; i++) { const at = new Date(Date.UTC(y, m - 1 + i, 1)).toISOString().slice(0, 7); if (at <= dates.end.slice(0, 7)) out.push(at); }
  return out;
}

function oneWayPreview(days: string[]): DatePreview {
  const today = new Date().toLocaleDateString("en-CA");
  return { trips: [...new Set(days)].filter((d) => d >= today).sort().map((d) => ({ depart: d, ret: d, long_weekend: null })), previous: null, error: null, plan: null, was: null };
}

/** `count`: trips searched, or null when the first search chooses them. */
function summary(trip: Trip, count: number | null, one: boolean, oneWay: number): string {
  const limit = (name: string, l: Trip["outbound"]) => {
    const parts = [l.depart_between && `leaves ${windowText(l.depart_between)}`, l.arrive_between && `lands ${windowText(l.arrive_between)}`].filter(Boolean);
    return parts.length ? `${name} ${parts.join(" and ")}` : null;
  };
  const stay = trip.prefs.min_hours_at_destination;
  return [
    count == null ? `we’ll take the ${trip.prefs.pto_day_cost && !one ? "best" : "cheapest"} ${one ? "days" : "trips"}` : count ? `${plural(count, one ? "day" : "trip")}${one ? ", one way" : ""}` : !oneWay ? "no matching trips" : null,
    oneWay ? plural(oneWay, "one-way date") : null,
    stopsRule(trip.prefs.max_stops).toLowerCase(),
    limit(one ? "flight" : "flight there", trip.outbound), one ? null : limit("flight home", trip.return),
    trip.prefs.only_carriers?.length && `only ${show("prefs.only_carriers", trip.prefs.only_carriers)}`,
    !one && stay && `at least ${plural(stay, "hour")} there`,
    trip.monitor.enabled ? `searched ${everyText(trip.monitor.weekday)}` : "searched when you ask",
  ].filter(Boolean).join(", ");
}

function limits({ prefs, outbound, return: back, tour }: Trip): string {
  const flights = tour ? TOUR_FLIGHTS.map(([part]) => tour[part]) : [outbound, back];
  return [
    prefs.max_duration_hours ? `up to ${prefs.max_duration_hours} h` : null,
    flights.some((l) => l?.arrive_same_day) ? "lands the same day" : null,
  ].filter(Boolean).join(", ").replace(/^./, (c) => c.toUpperCase()) || "No limits";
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
