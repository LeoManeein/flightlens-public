"use client";
import { useEffect, useState } from "react";
import { AirportPicker } from "@/components/airport-picker";
import { Changed } from "@/components/changed";
import { Check, Remove } from "@/components/form-controls";
import { Button, Pill } from "@/components/kit";
import { City, cityOf, codesOf } from "@/lib/airports";
import { api, Tour, TourPlace, TourPlan } from "@/lib/api";
import { list, plural } from "@/lib/format";

export const emptyPlace: TourPlace = { place: "", nights: 3, by: "fly", overnight: false };
const MOST = 6;

/** A day with its whole year: while 2038 is typed, the browser gives 0002, 0020 and 0203. */
export const typed = (day: string) => day >= "2000";

/** What these stops would search, worked out by the server with the search's own code. `plan` is null until they are filled in
 *  and checked. `retry` is set when they couldn't be. */
export function useTourPlan(origin: string, tour: Tour | null): { plan: TourPlan | null; retry: (() => void) | null } {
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
  return { plan: now?.plan ?? null, retry: now && !now.plan ? () => { setAnswer(null); setTries(tries + 1); } : null };
}

/** The whole trip as a list: home, the stops in order, and back. With one stop left, `onOne` goes back to the usual form. */
export function StopsEditor({ origin, tour, plan, retry, friend, cities, homeRule, onOrigin, onChange, onOne }: {
  origin: string; tour: Tour; plan: TourPlan | null; retry: (() => void) | null; friend: boolean; cities: City[]; homeRule: React.ReactNode;  // about the airport to land back at, when there is a choice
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
    set({ places: left });
  };
  const circle = places.length > 2 && cityName(places[0].place, "a") === cityName(places[last].place, "b");
  const free = (circle ? places.slice(1, -1).map((_, i) => nameOf(i + 1)) : places.map((_, i) => nameOf(i)));
  const spare = plan && !plan.problem ? plan.spare : 0;
  return (
    <section className="mt-4 border-b border-line pb-5 mb-5 scroll-my-24" aria-label="Stops" data-field="tour">
      <p className="text-sm text-muted">Searches every flight, there and back too. Already have your main flights? Start from the city they take you to.</p>
      <Changed field="tour.places"><ol className="stops">
        <li className="node">
          <div className="stop ends">
            <Changed field="origin"><AirportPicker small label="From" value={origin} onChange={onOrigin} /></Changed>
            <Changed field="tour.leave"><label className="ends-day"><span>Leave</span>
              <input type="date" className="input" value={tour.leave} onChange={(e) => set({ leave: e.target.value })} /></label></Changed>
          </div>
        </li>
        {places.map((p, i) => (
          <li key={i}>
            <div className="hop">
              <span className="picker"><select className="select" aria-label={`Getting from ${i ? nameOf(i - 1) : home} to ${nameOf(i)}`} value={p.by === "fly" ? "fly" : p.overnight ? "night" : "own"}
                onChange={(e) => edit(i, { by: e.target.value === "fly" ? "fly" : "own", overnight: e.target.value === "night" })}>
                <option value="fly">Find me a flight</option>
                <option value="own">I’ll get there myself</option>
                <option value="night">I’ll get there myself, overnight</option>
              </select></span>
              {i > 0 && <button type="button" className="link" onClick={() => swap(i)}>Swap<span className="sr-only"> {nameOf(i - 1)} and {nameOf(i)}</span></button>}
            </div>
            <div className="node">
              <div className="stop">
                <AirportPicker small label={`Stop ${i + 1}`} value={p.place} onChange={(place) => edit(i, { place })} />
                <span className="stepper" role="group" aria-label={`Nights in ${nameOf(i)}`}>
                  <button type="button" aria-label={`One night less in ${nameOf(i)}`} disabled={p.nights < 1} onClick={() => edit(i, { nights: p.nights - 1 })}>−</button>
                  <output aria-live="polite"><small>at least </small>{plural(p.nights, "night")}</output>
                  <button type="button" aria-label={`One night more in ${nameOf(i)}`} disabled={p.nights > 59} onClick={() => edit(i, { nights: p.nights + 1 })}>+</button>
                </span>
                <Remove label={`Remove ${nameOf(i)}`} onClick={() => remove(i)} />
              </div>
            </div>
          </li>
        ))}
        <li className="py-2.5"><Button disabled={places.length >= MOST} onClick={() => set({ places: [...places, emptyPlace] })}>Add another stop</Button></li>
        <li>
          <Changed field="tour.home_by" className="hop">
            <span className="picker"><select className="select" aria-label={`Getting home from ${nameOf(last)}`} value={tour.home_by} onChange={(e) => set({ home_by: e.target.value === "own" ? "own" : "fly" })}>
              <option value="fly">Find me a flight home</option>
              <option value="own">I’ll get home myself</option>
            </select></span>
          </Changed>
          <div className="node">
            <div className="stop ends">
              <p className="ends-name">{origin ? home : "Home"}</p>
              <Changed field="tour.back"><label className="ends-day"><span>{tour.home_by === "own" ? "Leave the last stop" : "Fly home"}</span>
                <input type="date" className="input" value={tour.back} min={tour.leave || undefined} onChange={(e) => set({ back: e.target.value })} /></label></Changed>
            </div>
          </div>
        </li>
      </ol></Changed>

      <h2 className="mt-5 mb-2.5">The days you leave and fly home</h2>
      <Changed field="tour.flex_days"><div role="group" aria-label="The days you leave and fly home" className="flex flex-wrap gap-2">
        {["Exactly these", "1 day either side", "2 days either side"].map((text, n) => <Pill key={n} on={tour.flex_days === n} onClick={() => set({ flex_days: n })}>{text}</Pill>)}
      </div></Changed>
      {spare > 0 && <p className="hint">You have {plural(plan!.nights, "night")} to spend, so {plural(spare, "night")} can go wherever the flights are cheapest.</p>}
      {free.length > 1 && (
        <Changed field="tour.any_order" className="mt-3"><Check checked={tour.any_order} onChange={(any_order) => set({ any_order })}
          hint={friend ? "Compares more plans, and takes more paid searches." : undefined}>{list(free)} can be in any order</Check></Changed>
      )}
      {places[0].by === "fly" && tour.home_by === "fly" && homeRule}
      {retry && <p role="alert" className="warn mt-3">Couldn’t check these stops, so the trip can’t be saved yet. <button type="button" className="link" onClick={retry}>Try again</button></p>}
      {plan?.problem && <p role="alert" className="warn mt-3">{plan.problem[0].toUpperCase() + plan.problem.slice(1)}.</p>}
    </section>
  );
}
