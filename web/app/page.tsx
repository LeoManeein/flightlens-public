"use client";
import dynamic from "next/dynamic";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import type { Route } from "@/components/globe";
import { Button, FlipPrice } from "@/components/kit";
import { api, Budget, Place, TripSummary } from "@/lib/api";
import { ago, day, dayAndTime, list, money, plural } from "@/lib/format";
import { runText, searchCount, useTripJob, withCost } from "@/lib/jobs";
import { useMe } from "@/lib/me";
import { airlinesOf, byBestFind, STATE_NAMES, stateText, stopsName, stopsRule, tripPrice, TripState, tripState } from "@/lib/trips";

const Globe = dynamic(() => import("@/components/globe"), { ssr: false });

const href = (t: TripSummary) => `/trip?name=${encodeURIComponent(t.trip.name)}`;
const placesOf = (t: TripSummary): (Place & { own?: boolean })[] => t.path ?? [t.from, t.to];
const cityOf = (p: { city: string | null; code: string }) => p.city ?? p.code;

export default function Overview() {
  const me = useMe();
  const [trips, setTrips] = useState<TripSummary[] | null>(null);
  const [budget, setBudget] = useState<Budget | null>(null);
  const [next, setNext] = useState<{ at: string; trips: string[] } | null>(null);
  const [failed, setFailed] = useState(false);
  const [picked, setPicked] = useState<string | null>(null);
  const [globe, setGlobe] = useState(false);

  const load = useCallback(() => {
    api<TripSummary[]>("/api/trips").then((t) => { setTrips(t.sort(byBestFind)); setPicked((p) => p ?? t[0]?.trip.name ?? null); setFailed(false); }).catch(() => setFailed(true));
    api<Budget>("/api/budget").then(setBudget).catch(() => {});
    api<{ upcoming: { trip: string; next_run: string | null }[] }>("/api/jobs?limit=1")
      .then(({ upcoming }) => {
        const at = upcoming.map((u) => u.next_run).filter((x): x is string => !!x).sort()[0];
        setNext(at ? { at, trips: upcoming.filter((u) => u.next_run === at).map((u) => u.trip) } : null);
      }).catch(() => {});
  }, []);
  useEffect(load, [load]);

  // The globe waits until the trips and prices are on screen.
  const ready = !!trips?.length;
  useEffect(() => {
    if (!ready) return;
    const wait = setTimeout(() => setGlobe(true), 60);
    return () => clearTimeout(wait);
  }, [ready]);

  const routes = useMemo(() => (trips ?? []).flatMap((t): Route[] => {
    const path = placesOf(t).flatMap(({ lat, lon, ...p }) => lat == null || lon == null ? [] : [{ ...p, lat, lon }]);
    return path.length < placesOf(t).length ? [] : [{ key: t.trip.name, path, state: tripState(t) }];
  }), [trips]);

  if (!trips) return <div className="page">{failed
    ? <div className="warn"><p className="font-medium">Can’t reach FlightLens</p><p className="text-sm text-muted">Your trips and prices are safe. Check that it’s running, then try again.</p>
      <Button className="mt-3" onClick={load}>Try again</Button></div>
    : <p className="text-muted" role="status">Loading your trips…</p>}</div>;

  if (!trips.length) return (
    <div className="page py-16">
      <h1>Where do you want to go?</h1>
      <p className="mt-2 mb-5 text-muted">Add a trip with a few dates. FlightLens finds the cheapest ones that fit your rules{me?.role === "owner" && ", for free"}.</p>
      <Link href="/edit" className="btn go">Add your first trip</Link>
    </div>
  );

  const current = trips.find((t) => t.trip.name === picked) ?? trips[0];
  // The city, or the trip's own name when two trips go to the same one.
  const nameOf = (name: string) => { const t = trips.find((x) => x.trip.name === name); return !t || trips.some((x) => x !== t && x.to.code === t.to.code) ? name : t.tour ? stopsName(t.tour) : cityOf(t.to); };
  const missing = trips.filter((t) => !routes.some((r) => r.key === t.trip.name));
  const states = new Set(routes.map((r) => r.state)), both = states.has("over") && states.has("priced");  // they share a line
  return (
    <>
    {failed && <div role="alert" className="warn m-4 flex flex-wrap items-center justify-between gap-3">
      <p className="font-medium">Couldn’t load the latest prices. These may be out of date.</p><Button onClick={load}>Try again</Button></div>}
    <div className="overview">
      <div className="stage">
        <div className="globe">{globe && <Globe routes={routes} selected={current.trip.name} onSelect={setPicked} />}</div>
        <div className="key">
          {(Object.keys(STATE_NAMES) as TripState[]).filter((s) => states.has(s) && !(both && s === "priced"))
            .map((s) => <span key={s}><LineSample state={s} />{both && s === "over" ? "Above target, or no target set" : STATE_NAMES[s]}</span>)}
          {missing.length > 0 && <span>Not on the globe, location unknown: {[...new Set(missing.flatMap(placesOf).filter((p) => p.lat == null).map((p) => p.code))].join(", ")}</span>}
        </div>
      </div>
      <Lead key={current.trip.name} t={current} first={current === trips[0]} reload={load} />
      <ul className="trip-list">
        {trips.map((t) => {
          const price = tripPrice(t), state = tripState(t), twin = trips.some((x) => x !== t && x.to.code === t.to.code);
          return (
            <li key={t.trip.name}>
              <button type="button" className="trip-row" aria-pressed={t === current} onClick={() => setPicked(t.trip.name)}>
                <span className="min-w-0 break-words">
                  <span className="font-medium">{t.tour ? list(t.tour) : cityOf(t.to)}</span> <span className="text-sm text-muted">{twin || t.tour ? t.trip.name : t.to.code}</span><br />
                  <span className={`text-sm ${state === "good" ? "text-hot" : "text-muted"}`}>{stateText(t)}</span>
                </span>
                <span className="num">{price != null ? money(price) : <><span aria-hidden>{state === "failed" ? "?" : "–"}</span><span className="sr-only">Price unknown</span></>}</span>
              </button>
            </li>
          );
        })}
      </ul>
      <div className="foot">
        <span>{next ? `Next automatic search: ${list(next.trips.map(nameOf))}, ${dayAndTime(next.at)}` : "No automatic searches planned"}</span>
        {budget && <Link href="/monitor" className="link">{plural(budget.remaining, "paid check")} left</Link>}
      </div>
    </div>
    </>
  );
}

function LineSample({ state }: { state: TripState }) {
  const dash = { failed: "6 4", none: "9 3 2 3", empty: "7 3 2 3 2 3", new: "0 5", past: "2 7" }[state as string];
  return (
    <svg width="24" height="6" aria-hidden>
      <path d="M1 3H24" fill="none" stroke={`var(${state === "good" ? "--accent" : state === "over" || state === "priced" ? "--ink" : "--muted"})`}
        strokeWidth={state === "good" ? 3 : 1.8} strokeDasharray={dash} strokeLinecap={state === "new" ? "round" : "butt"} />
    </svg>
  );
}

/** The selected trip: its best price, when to go, and the next step. */
function Lead({ t, first, reload }: { t: TripSummary; first: boolean; reload: () => void }) {
  const { job, done, error, run, follow, busy } = useTripJob(reload);
  const running = t.last_job?.status === "running" ? t.last_job : null;
  useEffect(() => { if (running) follow(running); }, [running, follow]);
  // Once a search starts, reload so this trip still shows it after another trip was picked.
  const started = job?.id;
  useEffect(() => { if (started && started !== t.last_job?.id) reload(); }, [started, t.last_job?.id, reload]);
  const { best, trip } = t, state = tripState(t), price = tripPrice(t);
  const total = t.dates.total + t.one_way.total, missed = t.dates.failed + t.one_way.failed;
  return (
    <section className="lead" aria-label="Selected trip">
      <p className="text-sm text-muted">{first && price != null ? "Best find right now" : "Selected trip"}</p>
      <h1 className="text-[22px]">{t.tour ? list(t.tour) : `${cityOf(t.from)} to ${cityOf(t.to)}`}</h1>
      <p className="my-2.5"><FlipPrice value={price} failed={state === "failed"} className="price" /></p>
      <p className={`font-medium ${state === "good" ? "text-hot" : ""}`}>{stateText(t)}</p>
      {best ? <p>{day(best.depart)} to {day(best.ret)}</p> : price != null ? null : state === "past" ? <p>Every date for this trip has passed.</p> : state === "new" ? <p>{stopsRule(trip.prefs.max_stops)}{trip.target_price != null && `, target ${money(trip.target_price)}`}</p>
        : <p>{state === "failed" ? "There may be flights. The search got no answer." : state === "empty" ? "The search worked and listed no flights." : "The search worked, but no flights meet every rule."}{t.one_way.price != null && ` One-way flights start at ${money(t.one_way.price)}.`}</p>}
      <p className="mb-3.5 text-sm text-muted">
        {best ? (best.confirmed ? `Airline price confirmed ${ago(best.at)}` : `Seller not confirmed. Checked ${ago(best.at)}`) : t.last_search && state !== "new" && state !== "past" ? `Checked ${ago(t.last_search)}` : ""}
        {best?.cheaper && <><br />Also found: {money(best.cheaper.price)} on {airlinesOf(best.cheaper.carriers)}, seller not confirmed</>}
        {price != null && missed > 0 && <><br />Couldn’t check {missed} of {searchCount(t, total)}</>}
      </p>
      <div className="flex flex-wrap gap-2">
        {state === "past" ? <Link href={`/edit?name=${encodeURIComponent(trip.name)}`} className="btn go">Change the dates</Link>
          : price != null || state === "none" || state === "empty" ? <Link href={href(t)} className="btn go">{t.tour ? "See flights" : "See dates"}</Link>
          : <Button kind="go" disabled={busy} onClick={() => run(trip.name, "search")}>{busy ? "Searching…" : withCost(state === "new" ? "Search now" : "Try again", t.search_cost)}</Button>}
        {price != null || state === "none" || state === "empty" ? <Button disabled={busy} onClick={() => run(trip.name, "search")}>{busy ? "Searching…" : withCost("Search again", t.search_cost)}</Button>
          : <Link href={href(t)} className="btn">Open trip</Link>}
      </div>
      {job && <div className="working mt-3" />}
      <p className="mt-2 text-sm empty:hidden" role="status">{error ?? (done ? `${runText(done)}.` : busy ? "This can take a few minutes. You can leave this page." : "")}</p>
    </section>
  );
}
