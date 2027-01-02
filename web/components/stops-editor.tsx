"use client";
import { useEffect, useState } from "react";
import { AirportPicker } from "@/components/airport-picker";
import { Changed } from "@/components/changed";
import { FlightDay } from "@/components/flight-day";
import { Check, Remove } from "@/components/form-controls";
import { Button, Pill } from "@/components/kit";
import { City, cityOf, codesOf } from "@/lib/airports";
import { api, Tour, TourPlace, TourPlan } from "@/lib/api";
import { Days, everyDay, flightDays, isExact, withEnds, withFlex } from "@/lib/flight-days";
import { day, list, plural } from "@/lib/format";

export const emptyPlace: TourPlace = { place: "", nights: 3, by: "fly", overnight: false };
const MOST = 6;

/** A day with its whole year: while 2038 is typed, the browser gives 0002, 0020 and 0203. */
export const typed = (day: string) => day >= "2000";

/** What these stops would search, worked out by the server with the search's own code. `plan` is null until they are filled in
 *  and checked. `retry` is set when they couldn't be. `stays`: the nights last worked out, to keep while it checks again. */
export function useTourPlan(origin: string, tour: Tour | null): { plan: TourPlan | null; retry: (() => void) | null; stays: TourPlan["stays"] } {
  // Flight times are left out: they don't change what is searched, so moving a slider asks nothing.
  const body = origin && tour && typed(tour.leave) && typed(tour.back) && tour.places.every((p) => p.place)
    ? JSON.stringify({ origin, tour: { ...tour, there: undefined, between: undefined, home: undefined } }) : null;
  const [answer, setAnswer] = useState<{ body: string; plan: TourPlan | null } | null>(null);
  const [tries, setTries] = useState(0);
  useEffect(() => {
    if (!body) return;
    const abort = new AbortController();
    const wait = setTimeout(() => {
      api<TourPlan>("/api/tour-plan", { method: "POST", body, signal: abort.signal }).then((plan) => setAnswer({ body, plan }))
        .catch(() => { if (!abort.signal.aborted) setAnswer({ body, plan: null }); });
    }, 200);
    return () => { clearTimeout(wait); abort.abort(); };
  }, [body, tries]);
  const now = body && answer?.body === body ? answer : null;
  return { plan: now?.plan ?? null, retry: now && !now.plan ? () => { setAnswer(null); setTries(tries + 1); } : null, stays: answer?.plan?.stays ?? null };
}

const range = ([a, b]: [number, number]) => (a === b ? plural(a, "night") : `${a} to ${plural(b, "night")}`);

/** What the days chosen leave open, from the server's answer. `days`: those of each flight, undefined for a way between stops
 *  without one. */
function daysHint(plan: TourPlan, days: (Days | undefined)[], names: string[]): string {
  const between = days.slice(1, -1), ends = [days[0], days[days.length - 1]].every((d) => isExact(d ?? null));
  if (ends && between.every((d) => d && isExact(d))) return "Every flight has its exact day, so the nights are set.";
  if (ends && !between.some(Boolean)) return plan.spare > 0 ? `You have ${plural(plan.nights, "night")} to spend, so ${plural(plan.spare, "night")} can go wherever the flights are cheapest.` : "";
  const lost = plan.left_out, one = lost.length === 1;
  const unused = lost.length && ` ${lost.length > 3 ? `${lost.length} of your days` : list(lost.map(day))} ${one ? "doesn’t" : "don’t"} fit, so ${one ? "it isn’t" : "they aren’t"} searched.`;
  return `Finds the cheapest total with ${list(plan.stays!.map((n, i) => `${range(n)} in ${names[i]}`))}.${unused || ""}`;
}

/** The whole trip as a list: home, the stops in order, and back. With one stop left, `onOne` goes back to the usual form. */
export function StopsEditor({ origin, tour, plan, stays, retry, friend, cities, homeRule, onOrigin, onChange, onOne }: {
  origin: string; tour: Tour; plan: TourPlan | null; stays: TourPlan["stays"]; retry: (() => void) | null; friend: boolean; cities: City[]; homeRule: React.ReactNode;  // about the airport to land back at, when there is a choice
  onOrigin: (o: string) => void; onChange: (t: Tour) => void; onOne: (place: string) => void;
}) {
  const { places } = tour, last = places.length - 1;
  const set = (patch: Partial<Tour>) => onChange({ ...tour, ...patch });
  const edit = (i: number, patch: Partial<TourPlace>) => set({ places: places.map((p, j) => (j === i ? { ...p, ...patch } : p)) });
  const cityName = (airports: string, none: string) => { const code = codesOf(airports)[0]; return code ? cityOf(cities, code)?.name ?? code : none; };
  const nameOf = (i: number) => cityName(places[i].place, `stop ${i + 1}`), home = cityName(origin, "home");
  // The way to get to a stop belongs to its place in the list, so it stays when two swap.
  const swap = (i: number) => set({ places: places.map((p, j) => { const other = j === i ? places[i - 1] : j === i - 1 ? places[i] : p; return { ...p, place: other.place, nights: other.nights }; }) });
  const remove = (i: number) => {
    const left = places.filter((_, j) => j !== i);
    if (left.length < 2) return onOne(left[0].place);
    set({ places: i ? left : [{ ...left[0], day: null, day_until: null }, ...left.slice(1)] });  // the first flight has the day you leave
  };
  const circle = places.length > 2 && cityName(places[0].place, "a") === cityName(places[last].place, "b");
  const free = (circle ? places.slice(1, -1).map((_, i) => nameOf(i + 1)) : places.map((_, i) => nameOf(i)));

  // Each flight's days, by its number: from home, to each stop after the first, and home.
  const days = flightDays(tour), end = places.length, today = new Date().toLocaleDateString("en-CA");
  const flown = (n: number) => (n === end ? tour.home_by : places[n].by) === "fly";
  const routeOf = (n: number) => `${n ? nameOf(n - 1) : home} to ${n === end ? home : nameOf(n)}`;
  const dated = places.flatMap((_, n) => (n && days[n] ? [n] : []));
  const setDays = (n: number, d: Days) => onChange(n === 0 ? withEnds(tour, d, days[end]) : n === end ? withEnds(tour, days[0], d)
    : { ...tour, any_order: tour.any_order && !d, places: places.map((p, i) => (i === n ? { ...p, day: d?.[0] ?? null, day_until: d && !isExact(d) ? d[1] : null } : p)) });
  const dayOf = (n: number) => {
    const middle = n > 0 && n < end, [leave, back] = [days[0], days[end]];
    const from = n && leave ? leave[0] : today;
    return <FlightDay route={routeOf(n)} days={days[n]} any={middle} from={from < today && !n ? today : from} to={middle ? back?.[1] : undefined} month={days[n]?.[0] ?? leave?.[0] ?? today}
      others={days.flatMap((d, i) => (i !== n && flown(i) ? everyDay(d) : []))} onChange={(d) => setDays(n, d)} />;
  };
  const hint = plan && !plan.problem ? daysHint(plan, days.map((d, n) => (flown(n) || n === 0 || n === end ? d : undefined)), places.map((_, i) => nameOf(i))) : "";
  return (
    <section className="mt-4 border-b border-line pb-5 mb-5 scroll-my-24" aria-label="Stops" data-field="tour">
      <p className="text-sm text-muted">Searches every flight, there and back too. Already have your main flights? Start from the city they take you to.</p>
      <Changed field="tour.places"><ol className="stops">
        <li className="node">
          <div className="stop ends">
            <Changed field="origin"><AirportPicker small label="From" value={origin} onChange={onOrigin} /></Changed>
          </div>
        </li>
        {places.map((p, i) => (
          <li key={i}>
            <div className="hop">
              <span className="picker"><select className="select" aria-label={`Getting from ${i ? nameOf(i - 1) : home} to ${nameOf(i)}`} value={p.by === "fly" ? "fly" : p.overnight ? "night" : "own"}
                onChange={(e) => edit(i, { by: e.target.value === "fly" ? "fly" : "own", overnight: e.target.value === "night", day: null, day_until: null })}>
                <option value="fly">Find me a flight</option>
                <option value="own">I’ll get there myself</option>
                <option value="night">I’ll get there myself, overnight</option>
              </select></span>
              {i === 0 ? <Changed field="tour.leave"><Changed field="tour.leave_until" className="ends-day">{!flown(0) && <span>Leave</span>}{dayOf(0)}</Changed></Changed> : flown(i) && dayOf(i)}
              {i > 0 && <button type="button" className="link" onClick={() => swap(i)}>Swap<span className="sr-only"> {nameOf(i - 1)} and {nameOf(i)}</span></button>}
            </div>
            <div className="node">
              <div className="stop">
                <AirportPicker small label={`Stop ${i + 1}`} value={p.place} onChange={(place) => edit(i, { place })} />
                {isExact(days[i]) && isExact(days[i + 1]) ? (
                  <span className="stepper known" role="group" aria-label={`Nights in ${nameOf(i)}`}><output aria-live="polite">{stays?.[i] ? plural(stays[i][0], "night") : "Nights"} <small>from your dates</small></output></span>
                ) : <span className="stepper" role="group" aria-label={`Nights in ${nameOf(i)}`}>
                  <button type="button" aria-label={`One night less in ${nameOf(i)}`} disabled={p.nights < 1} onClick={() => edit(i, { nights: p.nights - 1 })}>−</button>
                  <output aria-live="polite"><small>at least </small>{plural(p.nights, "night")}</output>
                  <button type="button" aria-label={`One night more in ${nameOf(i)}`} disabled={p.nights > 59} onClick={() => edit(i, { nights: p.nights + 1 })}>+</button>
                </span>}
                <Remove label={`Remove ${nameOf(i)}`} onClick={() => remove(i)} />
              </div>
            </div>
          </li>
        ))}
        <li className="py-2.5"><Button disabled={places.length >= MOST} onClick={() => set({ places: [...places, emptyPlace] })}>Add another stop</Button></li>
        <li>
          <div className="hop">
            <Changed field="tour.home_by"><span className="picker"><select className="select" aria-label={`Getting home from ${nameOf(last)}`} value={tour.home_by} onChange={(e) => set({ home_by: e.target.value === "own" ? "own" : "fly" })}>
              <option value="fly">Find me a flight home</option>
              <option value="own">I’ll get home myself</option>
            </select></span></Changed>
            <Changed field="tour.back"><Changed field="tour.back_until" className="ends-day">{!flown(end) && <span>Leave {nameOf(last)}</span>}{dayOf(end)}</Changed></Changed>
          </div>
          <div className="node">
            <div className="stop ends">
              <p className="ends-name">{origin ? home : "Home"}</p>
            </div>
          </div>
        </li>
      </ol></Changed>

      <h2 className="mt-5 mb-2.5">The days you leave and fly home</h2>
      <Changed field="tour.flex_days"><div role="group" aria-label="The days you leave and fly home" className="flex flex-wrap gap-2">
        {["Exactly these", "1 day either side", "2 days either side"].map((text, n) => <Pill key={n} on={tour.flex_days === n && !tour.leave_until && !tour.back_until} onClick={() => onChange(withFlex(tour, n))}>{text}</Pill>)}
      </div></Changed>
      {hint && <p className="hint" aria-live="polite">{hint}</p>}
      {free.length > 1 && (
        <Changed field="tour.any_order" className="mt-3"><Check checked={tour.any_order && !dated.length} disabled={dated.length > 0} onChange={(any_order) => set({ any_order })}
          hint={dated.length ? `Off while ${dated.length > 1 ? "flights between stops have their own days" : `${routeOf(dated[0])} has its own day`}.` : friend ? "Compares more plans, and takes more paid searches." : undefined}>{list(free)} can be in any order</Check></Changed>
      )}
      {places[0].by === "fly" && tour.home_by === "fly" && homeRule}
      {retry && <p role="alert" className="warn mt-3">Couldn’t check these stops, so the trip can’t be saved yet. <button type="button" className="link" onClick={retry}>Try again</button></p>}
      {plan?.problem && <p role="alert" className="warn mt-3">{plan.problem[0].toUpperCase() + plan.problem.slice(1)}.</p>}
    </section>
  );
}
