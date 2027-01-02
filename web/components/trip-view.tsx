"use client";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { DateBoard } from "@/components/date-board";
import { offText } from "@/components/price-calendar";
import { OneWayDays, OneWayPick } from "@/components/one-way-days";
import { FlightsPanel, formulaParts, score, Shown } from "@/components/flights";
import { Button, FlipPrice, Pill, Tails, Technical } from "@/components/kit";
import { PriceHistory } from "@/components/price-history";
import { SearchBox } from "@/components/search-box";
import { TourPage } from "@/components/tour-view";
import { ChecksRow, OneWayRow, QuotesRow } from "@/components/trip-extras";
import { WatchedFlights } from "@/components/watching";
import { sellersOf } from "@/lib/airlines";
import { either } from "@/lib/airports";
import { api, ApiError, Budget, FlexTrip, History, Offer, Pair, Results, RunSummary, SearchCost, Trip, WatchStatus } from "@/lib/api";
import { ago, day, list, money, monthDay, nights, onMyClock, pastDay, plural } from "@/lib/format";
import { NoFlights } from "@/components/no-flights";
import { Change, getField, isOneWay, put, Tree } from "@/lib/trip-fields";
import { ruleText } from "@/lib/rules";
import { JobKind, notSearched, useTripJob, withCost } from "@/lib/jobs";
import { whenRuns } from "@/lib/search-times";
import { airlinesOf, daysOff, pairKey, pairState, range, routeText, rulesText, sourceText, targetText, watches, watchText } from "@/lib/trips";

type Sort = "best" | "low" | "off";
type Priced = Pair & { pick: NonNullable<Pair["pick"]> };
type Data = { trip: Trip; res: Results; hist: History; pairs: Pair[]; never: boolean };
const SORTS: Record<Sort, { name: string; top: string; order: (a: Priced, b: Priced) => number }> = {
  best: { name: "Best overall", top: "Your best match", order: (a, b) => a.pick.rank_cost - b.pick.rank_cost || a.pick.price - b.pick.price },
  low: { name: "Lowest price", top: "Lowest price", order: (a, b) => a.pick.price - b.pick.price || a.pick.rank_cost - b.pick.rank_cost },
  off: { name: "Fewest days off", top: "Fewest days off", order: (a, b) => a.pick.pto_days - b.pick.pto_days || a.pick.price - b.pick.price },
};
const TOP = 5;
const FEW = 4;  // up to this many dates, the board above already shows all a ranking would

/** A trip that was never searched has no results, so its dates come from the same date code the search uses. */
async function unsearchedPairs(trip: Trip): Promise<Pair[]> {
  if (isOneWay(trip) || (!trip.dates.flex && !trip.dates.pairs.length && !(trip.dates.start && trip.dates.end))) return [];
  const { trips, chosen } = await api<{ trips: FlexTrip[] | null; chosen?: FlexTrip[] }>("/api/trip-dates", { method: "POST", body: JSON.stringify(trip.dates) });
  return ((trips ?? chosen ?? []) as { depart: string; ret: string }[]).map((t) => ({ ...t, status: "new", errors: [], options: [], needs_fare: [], rejected: [], depart_holiday: null, ret_holiday: null,
    ruled_out: null, pick: null, verified: null, older_check: null, same_home_price: null, n_passing: 0, n_needs_fare: 0, n_rejected: 0 }));
}

export default function TripView() {
  const name = useSearchParams().get("name") ?? "";
  return <TripPage key={name} name={name} />;
}

function TripPage({ name }: { name: string }) {
  const [data, setData] = useState<Data | null>(null);
  const [budget, setBudget] = useState<Budget | null>(null);
  const [cost, setCost] = useState<SearchCost | null>();  // undefined until known, so a paid search is never called free
  const [home, setHome] = useState<boolean | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [asked, setSort] = useState<Sort>("best");
  const [picked, setPicked] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const [onDay, setOnDay] = useState<OneWayPick | null>(null), [dayOpen, setDayOpen] = useState(true);  // the same for a one-way trip
  const [start, setStart] = useState<{ pair: string; key: string; n: number } | null>(null);  // watched flights to open the panel with
  const [shown, setShown] = useState<Shown | null>(null);  // the flights on the page
  const [leave, setLeave] = useState<string | null>(null);  // only flights from this one of the trip's airports
  const [note, setNote] = useState<string | null>(null);
  const [loosened, setLoosened] = useState<Change | null>(null);  // the rule just changed from this page, to undo
  const [tooMany, setTooMany] = useState(false);  // dates that couldn’t be added
  const readout = useRef<HTMLDivElement>(null);
  const saves = useRef(Promise.resolve());
  const q = encodeURIComponent(name);

  const checkHome = useCallback(() => { api<{ online: boolean | null }>("/api/home").then((h) => setHome(h.online)).catch(() => {}); }, []);
  useEffect(() => {  // while it's away, notice when it comes back
    if (home !== false) return;
    const t = setInterval(checkHome, 10_000);
    return () => clearInterval(t);
  }, [home, checkHome]);

  const latest = useRef(0);
  const load = useCallback(() => {
    const mine = ++latest.current;  // an answer that arrives after a newer one is old news
    api<Budget>("/api/budget").then(setBudget).catch(() => {});
    api<SearchCost | null>(`/api/trips/${q}/search-cost`).then(setCost).catch(() => setCost(undefined));
    checkHome();
    Promise.all([api<Trip>(`/api/trips/${q}`), api<Results>(`/api/trips/${q}/results${leave ? `?leave=${leave}` : ""}`), api<History>(`/api/trips/${q}/history`)])
      .then(async ([trip, res, hist]) => {
        // A saved search can be older than some of its dates. Without any still ahead, show the dates the next search would cover.
        const today = new Date().toLocaleDateString("en-CA"), ahead = res.pairs.filter((p) => p.depart >= today);
        const pairs = ahead.length ? ahead : await unsearchedPairs(trip), coming = (rows: Results["outbound_only"]) => rows.filter((r) => r.depart >= today);
        if (mine !== latest.current) return;
        setData({ trip, res: { ...res, outbound_only: coming(res.outbound_only), inbound_only: coming(res.inbound_only) }, hist, pairs, never: !ahead.length });
        setProblem(null);
      })
      .catch((e) => mine === latest.current && setProblem(e instanceof ApiError && e.status === 404 ? "missing" : "down"));
  }, [q, leave, checkHome]);
  const { job, done, error, run, follow, busy } = useTripJob(load);
  useEffect(() => {
    load();
    api<{ runs: RunSummary[] }>(`/api/jobs?limit=1&trip=${q}`).then(({ runs }) => { if (runs[0]?.status === "running") follow(runs[0]); }).catch(() => {});
  }, [load, follow, q]);

  const byPrice = !!data?.trip.dates.flex?.nights && !data.trip.prefs.pto_day_cost && !data.trip.prefs.extra_day_value;  // such as two months: days off hardly differ
  const sort = byPrice ? "low" : asked;
  const ranked = useMemo(() => (data?.pairs ?? []).filter((p): p is Priced => !!p.pick).sort(SORTS[sort].order), [data, sort]);

  if (!data) return (
    <div className="page">
      {problem === "missing" ? <div className="warn"><p className="font-medium wrap-anywhere">There’s no trip called “{name}”</p><p className="mt-1 text-sm text-muted">It may have been renamed or deleted.</p><Link href="/" className="btn mt-3">See your trips</Link></div>
        : problem ? <div className="warn"><p className="font-medium">Can’t reach FlightLens</p><p className="text-sm text-muted">Check that it’s running, then try again.</p><Button className="mt-3" onClick={load}>Try again</Button></div>
          : <p className="text-muted" role="status">Loading this trip…</p>}
    </div>
  );

  const { trip, res, hist, pairs, never } = data;
  const city = res.to.city ?? trip.destination;
  const top = ranked[0] ? pairKey(ranked[0]) : null;
  const current = pairs.find((p) => pairKey(p) === picked) ?? ranked[0] ?? pairs[0] ?? null;
  const key = current && pairKey(current);
  const several = [trip.origin, trip.destination].some((x) => x.includes(","));
  const one = pairs.length === 1;
  const failed = pairs.filter((p) => pairState(p) === "failed" && !never);
  const limited = notSearched(failed.flatMap((p) => p.errors));
  const blank = current && !never ? whyBlank(current) : null;
  const oneWay = isOneWay(trip);
  const choosing = !!trip.dates.flex?.estimate && !pairs.length && !trip.outbound_dates.length;  // the first search picks the dates
  const best = [...ranked].sort(SORTS.best.order);
  const today = new Date().toLocaleDateString("en-CA");
  const days = trip.outbound_dates.filter((d) => d >= today);
  const choices = pairs.length + [...trip.outbound_dates, ...trip.inbound_dates].filter((d) => d >= today).length;

  // One save at a time, each on top of what is stored by then, so a second click never undoes the first.
  const saveTrip = (change: (stored: Trip) => Trip, failed: string | null) => {
    const saved = saves.current.then(async () => {
      try {
        const stored = await api<Trip>(`/api/trips/${q}`);
        await api(`/api/trips/${q}`, { method: "PUT", body: JSON.stringify(change(stored)) });
        setNote(null);
        load();
        return true;
      } catch { setNote(failed); return false; }
    });
    saves.current = saved.then(() => {});
    return saved;
  };
  const changeWatch = (change: (watch: Trip["watch"]) => Trip["watch"]) => saveTrip((stored) => ({ ...stored, watch: change(stored.watch) }), "Couldn’t save your watched flights. Try again.");
  const setRule = (field: string, value: unknown) => saveTrip((stored) => put(stored as unknown as Tree, field.split("."), value) as unknown as Trip, "Couldn’t change that rule. Try again.");
  const loosen = async (field: string, value: unknown) => {
    const from = getField({ ...trip, date_mode: "patterns" }, field);
    setPicked(key);  // stay on these dates while the list is put in a new order
    if (await setRule(field, value)) setLoosened({ field, from, to: value });
  };
  const watching = (o: Offer) => trip.watch.some((w) => watches(w, o));
  const toggleWatch = (o: Offer) => {
    const [out, back] = o.itineraries;
    const others = (watch: Trip["watch"]) => watch.filter((w) => !watches(w, o));
    changeWatch(watching(o) ? others : (watch) => [...others(watch), {
      label: `${sellersOf(o.carriers).join("+")} ${out.depart.slice(5, 10)}–${(back ?? out).depart.slice(5, 10)}`,
      out_date: out.depart.slice(0, 10), out_flights: out.flights, ret_date: back ? back.depart.slice(0, 10) : null, ret_flights: back ? back.flights : [],
    }]);
  };
  const showFlights = (k: string) => {
    setPicked(k);
    setOpen(true);
    readout.current?.scrollIntoView({ block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  };
  const isShown = (w: WatchStatus) => (oneWay ? dayOpen : open) && !!w.key && w.key === shown?.key;
  const canShow = (w: WatchStatus) => !!w.key && (w.ret_date ? !never && !leave && pairs.some((p) => p.depart === w.out_date && p.ret === w.ret_date)
    : oneWay && !!res.outbound_only.find((r) => r.depart === w.out_date)?.options.some((o) => o.key === w.key));
  const showWatched = (w: WatchStatus) => {
    if (!w.ret_date) { setOnDay({ day: w.out_date, flight: w.key! }); setDayOpen(true); return; }
    const pair = pairKey({ depart: w.out_date, ret: w.ret_date });
    setStart((s) => ({ pair, key: w.key!, n: (s?.n ?? 0) + 1 }));
    showFlights(pair);
  };
  const changeSort = (s: Sort) => { setSort(s); setPicked(null); };

  const track = async (p: { depart: string; ret: string | null }) => { setTooMany(false); setTooMany(!await saveTrip((t) => (p.ret ? { ...t, dates: { ...t.dates, pairs: [...t.dates.pairs, [p.depart, p.ret]] } } : { ...t, outbound_dates: [...t.outbound_dates, p.depart] }),
    null)); };

  const roundTrips = trip.dates.pairs.length > 0 || !!(trip.dates.start && trip.dates.end) || hist.runs.some((r) => r.best_price != null || r.best_verified != null);
  const ranking = ranked.length > FEW, chart = (ranked.length > 1 || oneWay) && hist.runs.length > 1;
  const historyName = one ? "Lowest price on these dates" : "Lowest price on any of your dates";
  const historyBody = (
    <>
      {(roundTrips || oneWay) && <p className="mb-2 text-sm text-muted">The cheapest flights that fit your rules in each search, so they can be different flights each time{one ? "" : " and cost less than your best match"}. {oneWay ? "" : "For one pair of flights, choose View flights."}</p>}
      {roundTrips || oneWay ? <PriceHistory runs={hist.runs} target={trip.target_price} /> : <p className="text-muted">Price history covers round trips, and this trip only has one-way dates.</p>}
      {res.reference.length > 0 && <p className="mt-2.5 text-sm text-muted">Older prices you noted, not current: {list(res.reference.map((r) => `${money(r.price)} (${r.description}${r.observed ? `, ${r.observed}` : ""})`))}.</p>}
    </>
  );
  const lostTouch = problem && <div role="alert" className="warn mb-4 flex flex-wrap items-center justify-between gap-3"><p className="font-medium">Couldn’t load the latest prices. These may be out of date.</p><Button onClick={load}>Try again</Button></div>;
  const box = { trip, budget, cost, home, lastSearch: res.run?.started_at ?? null, job, done, error, busy, onRun: (k: JobKind) => { run(name, k); } };
  if (trip.tour) return (
    <TourPage trip={trip} res={res} hist={hist} warning={lostTouch}
      searchBox={({ picked, ...more }) => <SearchBox {...box} {...more} onRun={(k) => { run(name, k, k === "verify" ? picked : undefined); }} />} />
  );
  const looking = (oneWay ? dayOpen : open && !never) && shown && (oneWay || shown.key.includes(" || ")) ? shown : null;
  const confirmShown = ({ key: flight, offer }: Shown) => {
    if (!offer) return;
    // Stay on these flights when the new price changes which are the best.
    if (oneWay) setOnDay({ day: offer.itineraries[0].depart.slice(0, 10), flight }); else setPicked(key);
    run(name, "verify", { flights: flight, ticketing: offer.ticketing });
  };
  const searchBox = (
    <SearchBox {...box} dates={choices} looking={looking} onConfirm={confirmShown}
      hasOptions={pairs.some((p) => p.options.length || p.needs_fare.length) || [...res.outbound_only, ...res.inbound_only].some((r) => r.options.length)} />
  );
  return (
    <div className="trip">
      {lostTouch}
      <div className="flex flex-wrap items-end justify-between gap-3.5">
        <div className="min-w-0 flex-[1_1_380px]">
          <p className="text-sm text-muted wrap-anywhere">
            {trip.name}, {either(trip.origin)} to {either(trip.destination)}. {rulesText(trip)} {trip.target_price != null && `Target ${money(trip.target_price)}. `}
            {trip.monitor.enabled ? `Searched ${whenRuns(trip.monitor)}.` : "Searched only when you ask."}{oneWay && " One way."}
          </p>
          <div className="mt-1 flex flex-wrap items-center gap-x-3.5 gap-y-1.5">
            <h1>{one ? `${city}, ${monthDay(pairs[0].depart)} to ${monthDay(pairs[0].ret)}` : pairs.length || oneWay || choosing ? `When should you go to ${city}?` : choices ? `One-way flights, ${either(trip.origin)} and ${city}` : `${either(trip.origin)} to ${city}`}</h1>
            <Link href={`/edit?name=${q}`} className="link text-sm">Edit trip</Link>
          </div>
        </div>
        {ranked.length > 1 && !byPrice && (
          <div className="flex flex-wrap gap-2" role="group" aria-label="Sort by">
            {(Object.keys(SORTS) as Sort[]).map((s) => <Pill key={s} on={s === sort} onClick={() => changeSort(s)}>{SORTS[s].name}</Pill>)}
          </div>
        )}
      </div>

      {res.leave_from.length > 0 && !never && (
        <div role="group" aria-label="Leave from" className="mt-4">
          <span className="label">Leave from, with the price of the best match at each</span>
          <div className="flex flex-wrap gap-2">
            <Pill on={!leave} onClick={() => { setLeave(null); setPicked(null); }}>Any airport</Pill>
            {res.leave_from.map((a) => <Pill key={a.code} on={leave === a.code} onClick={() => { setLeave(a.code); setPicked(null); }}><b className="font-semibold">{a.code}</b> {a.price != null ? money(a.price) : "no price"}{a.confirmed && <span className="text-sm"> confirmed</span>}</Pill>)}
          </div>
        </div>
      )}
      {loosened && (
        <p role="status" className="mt-4 text-sm">Rule changed for this trip: {turnedOff(loosened) ? `“${ruleText(loosened.field, loosened.from)}” is off` : ruleText(loosened.field, loosened.to)}.{" "}
          <button type="button" className="link" onClick={async () => { if (await setRule(loosened.field, loosened.from)) setLoosened(null); }}>Undo</button></p>
      )}
      {res.needs_search && !never && (
        <div role="status" className="warn mt-4 flex flex-wrap items-center justify-between gap-3">
          <div className="min-w-0">
            <p className="font-medium">Your rules are looser than in the last search</p>
            <p className="text-sm text-muted">That search left out flights your old rules didn’t allow, so there may be better ones than these.</p>
          </div>
          <Button disabled={busy || home === false || cost === undefined} onClick={() => run(name, "search")}>{busy ? "Searching…" : withCost("Search again", cost)}</Button>
        </div>
      )}
      <WatchedFlights watched={res.watched} trip={trip} beat={res.price_to_beat} shown={isShown} canShow={canShow} onShow={showWatched}
        onStop={(i) => changeWatch((watch) => watch.filter((w) => JSON.stringify(w) !== JSON.stringify(trip.watch[i])))} />
      {current && key && (blank ? (
        <NoFlights ref={readout} kind={blank} trip={trip} pair={current} city={city} leave={leave} one={one} cost={cost} busy={busy} away={home === false} open={open} onToggle={() => setOpen(!open)} onFix={loosen}
          onStops={async (max) => { if (await setRule("prefs.max_stops", max)) run(name, "search"); }} onRetry={() => run(name, "search")} />
      ) : (
        <Readout place={res.to.city ? `in ${res.to.city}` : "there"} several={several} leave={leave} ref={readout} pair={current} never={never} rank={ranked.findIndex((p) => pairKey(p) === key) + 1} of={ranked.length} top={SORTS[sort].top} cost={cost}
          target={trip.target_price} open={open} busy={busy} away={home === false} onToggle={() => setOpen(!open)} onSearch={() => run(name, "search")} />
      ))}
      {choosing && <p className="my-5">No dates chosen yet. The first search gets price estimates and picks the cheapest for you, or <Link href={`/edit?name=${q}`} className="link">choose them yourself</Link>.</p>}
      {oneWay && (days.length > 0 || res.outbound_only.length > 0) && <OneWayDays trip={trip} days={days} res={res} pick={onDay} onPick={setOnDay} open={dayOpen} onToggle={() => setDayOpen(!dayOpen)} onShown={setShown} watching={watching} onWatch={toggleWatch} busy={busy || home === false} cost={cost} onRetry={() => run(name, "search")} />}
      {!!res.partly_priced && <p role="status" className="warn my-3.5"><b className="font-medium">{res.partly_priced === 1 ? "One long round trip was" : `${res.partly_priced} long round trips were`} only partly checked.</b> Over 31 nights the free search leaves out most airlines, and the full search didn’t run or got no answer. Cheaper round trips may exist.</p>}
      {!pairs.length && choices === 0 && !choosing && <p className="my-5 text-muted">This trip has no dates left to search. <Link href={`/edit?name=${q}`} className="link">Change the dates</Link></p>}
      {pairs.length > 1 && key && (
        <DateBoard pairs={pairs} current={key} top={top} never={never} hover={!open} onMove={setPicked} onPick={setPicked} />
      )}
      {open && current && !never && (
        <FlightsPanel key={`${key} ${leave} ${start?.pair === key ? start.n : ""}`} start={start?.pair === key ? start.key : undefined} onShown={setShown} leave={leave} pair={current} trip={trip} res={res} rank={best.findIndex((p) => pairKey(p) === key) + 1 || null} watching={watching} onWatch={toggleWatch} onOutdated={() => { setPicked(key); load(); }} />
      )}
      {note && <p className="mt-3" role="alert">{note}</p>}

      {one && failed.length > 0 && !open && !blank && <Technical lines={failed[0].errors} />}
      {!one && failed.length > 0 && (
        <div className="warn mt-3.5 flex flex-wrap items-center justify-between gap-3">
          <div className="min-w-0">
            <p className="font-medium">{limited ? "Didn’t search" : "Couldn’t check"} {failed.length === pairs.length ? `any of the ${pairs.length} date choices` : `${failed.length} of ${pairs.length} date choices`}</p>
            <p className="text-sm text-muted">{limited ? <>They would go over this trip’s limit of paid searches, so their prices are unknown. <Link href={`/edit?name=${q}`} className="link">Change the limit or the dates</Link></> : "The search got no answer, so the price is unknown. There may be flights."}</p>
            <Technical lines={failed.flatMap((p) => p.errors.map((e) => `${range(p)}: ${e}`))} className="mt-1" />
          </div>
          {failed.length < pairs.length && !limited && <Button disabled={busy || home === false || cost === undefined} onClick={() => run(name, "search")}>{busy ? "Searching…" : withCost("Try again", cost)}</Button>}
        </div>
      )}

      <div className={`trip-columns ${ranking ? "" : chart ? "two" : "single"}`}>
        {ranking && <Ranked pairs={ranked} sort={sort} trip={trip} onOpen={showFlights} />}
        <div>
          {searchBox}
          {chart && <div className={ranking ? "mt-7" : "max-[760px]:mt-7"}><h2 className="mb-1.5">{historyName}</h2>{historyBody}</div>}
        </div>
      </div>

      {res.estimates && res.estimates.prices.length > 0 && (
        <section className="mt-7" aria-label="Dates you’re not tracking">
          <h2>Dates you’re not tracking</h2>
          <p className="text-sm text-muted">Google’s price estimates, not prices to book. Checked {ago(res.estimates.at)}{(res.estimates.origin || res.estimates.destination) && `, ${[res.estimates.origin && `from ${res.estimates.origin}`, res.estimates.destination && `to ${res.estimates.destination}`].filter(Boolean).join(" ")} only`}.</p>
          <ul className="picked wide">
            {res.estimates.prices.map((p) => (
              <li key={p.depart + p.ret}><span>{day(p.depart)}{p.ret && ` to ${day(p.ret)}`}<span className="block text-sm text-muted">About {money(p.price)}{!byPrice && p.days_off && `, ${offText(p.days_off)}`}</span></span>
                <Button className="!py-1.5 shrink-0 whitespace-nowrap text-sm" aria-label={`Track ${day(p.depart)}${p.ret ? ` to ${day(p.ret)}` : ""} too`} onClick={() => track(p)}>Track this too</Button></li>
            ))}
          </ul>
          <p role="status" className="mt-2 text-sm font-medium empty:hidden">{tooMany && <>Couldn’t add those dates. This trip may already have as many as it can search. <Link href={`/edit?name=${q}`} className="link">Remove one first</Link></>}</p>
        </section>
      )}

      <div className="rows mt-6">
        {!chart && (
          <details className="row-item"><summary><b>{historyName}</b><span>{roundTrips || oneWay ? lastFound(hist) ?? "Starts with your first search" : "Round trips only"}</span></summary><div>{historyBody}</div></details>
        )}
        {!oneWay && <OneWayRow trip={trip} res={res} busy={busy || home === false} cost={cost} onRetry={() => run(name, "search")} />}
        <QuotesRow trip={name} one={oneWay} quotes={hist.quotes} beat={res.price_to_beat} onSaved={load} />
        <ChecksRow checks={res.verifications} about={watchText(trip)} watching={watching} onWatch={toggleWatch} />
      </div>
      <p className="mt-4 text-sm text-muted">
        Search prices come from Google Flights and don’t say who sells them. A confirmed price is the airline’s own fare that meets your carry-on rule.
      </p>
    </div>
  );
}

/** What to explain when the selected dates have no price. Null: the usual summary says it. */
function whyBlank(p: Pair): "rules" | "empty" | "unknown" | null {
  const state = pairState(p);
  if (state === "none") return p.ruled_out ? "rules" : p.status === "no_results" ? "empty" : null;
  return state === "failed" && !p.needs_fare.length && !p.rejected.length && !notSearched(p.errors) ? "unknown" : null;
}

const turnedOff = ({ to }: Change) => to == null || typeof to === "boolean" || (Array.isArray(to) && !to.length);

function lastFound(hist: History): string | null {
  const last = [...hist.runs].reverse().find((r) => r.best_verified != null || r.best_price != null);
  return last ? `Last found ${money(last.best_verified ?? last.best_price)} on ${pastDay(onMyClock(last.started_at))}` : hist.runs.length ? "No price found yet" : null;
}

/** The selected dates at a glance. Price, days off and nights change together as you move across the board. */
function Readout({ ref, place, several, leave, pair, never, rank, of, top, cost, target, open, busy, away, onToggle, onSearch }: {
  ref: React.Ref<HTMLDivElement>; place: string; several: boolean; leave: string | null; pair: Pair; never: boolean; rank: number; of: number; top: string; cost: SearchCost | null | undefined; target: number | null; open: boolean; busy: boolean; away: boolean; onToggle: () => void; onSearch: () => void;
}) {
  const { pick, older_check: older } = pair;
  const state = never ? "new" : pairState(pair);
  const found = state === "failed" && pair.needs_fare.length + pair.rejected.length > 0;  // one search failed, another found flights
  const retry = <Button kind={found ? "" : "go"} disabled={busy || away || cost === undefined} onClick={onSearch}>{busy ? "Searching…" : withCost(never ? "Search now" : "Try again", cost)}</Button>;
  const view = <Button kind="go" aria-expanded={open} onClick={onToggle}>{open ? "Hide flights" : "View flights"}</Button>;
  const goal = pick && targetText(pick.price, target), under = !!pick && target != null && Math.round(pick.price) <= Math.round(target);
  const stay = plural(nights(pair), "night");
  const text = pick ? `${daysOff(pick.pto_days)}. ${pick.confirmed ? `Airline price confirmed ${ago(pick.at)}` : `Seller not confirmed. ${sourceText(pick.provider, pick.at)}`}`
    : { new: `${plural(nights(pair), "night")}. Not searched yet`, failed: found ? "One search for these dates failed. The flights found so far don’t meet every rule." : notSearched(pair.errors) ? "Not searched, to stay within this trip’s limit of paid searches." : "Couldn’t check these dates. There may be flights.",
        fare: "Flights fit, but only a pricier fare includes a carry-on. Confirming with the airline finds that price.", none: pair.status === "no_results" ? `The search worked and listed no flights${leave ? ` from ${leave}` : ""}.` : "Flights were found, but none meet every rule.", priced: "" }[state];
  return (
    <div className="readout" ref={ref}>
      <FlipPrice value={pick?.price} failed={state === "failed"} className="price" />
      <div className="min-w-0">
        <p className="text-lg leading-snug">{range(pair)}</p>
        {pick && <p className="font-medium">{pick.stay_hours && nights(pair) <= 14 ? `${plural(Math.round(pick.stay_hours), "hour")} ${place}, ` : ""}{stay}</p>}
        {several && pick && <p className="font-medium">{routeText(pick.legs)}</p>}
        <p className="text-muted">{text}</p>
        {pick?.cheaper && <p><b className="font-medium">Also found: {money(pick.cheaper.price)}</b> on {airlinesOf(pick.cheaper.carriers)}{several && `, ${routeText(pick.cheaper.legs)}`}. Seller not confirmed.</p>}
        {pick ? (
          <p className="text-muted">
            {of > 1 && <span className={rank === 1 ? "font-medium text-hot" : ""}>{rank === 1 ? top : `Ranked ${rank} of ${of}`}{goal && ". "}</span>}
            {goal && <span className={under ? "font-medium text-hot" : ""}>{goal}</span>}
          </p>
        ) : older ? <p className="text-muted">Last airline price {money(older.price)}, {ago(older.checked_at)}. Not current.</p> : null}
      </div>
      {found ? <div className="flex flex-wrap gap-2">{view}{retry}</div> : pick || state === "none" || state === "fare" ? view : retry}
    </div>
  );
}

/** Every priced date choice in order. Rows slide to their new place when the order changes. */
function Ranked({ pairs, sort, trip, onOpen }: { pairs: Priced[]; sort: Sort; trip: Trip; onOpen: (key: string) => void }) {
  const [all, setAll] = useState(false);
  const box = useRef<HTMLOListElement>(null);
  const places = useRef(new Map<string, number>());
  const shown = all ? pairs : pairs.slice(0, TOP);
  const { pto_day_cost: dayOff, extra_day_value: dayThere } = trip.prefs;
  useLayoutEffect(() => {
    const still = matchMedia("(prefers-reduced-motion: reduce)").matches, before = places.current, now = new Map<string, number>();
    for (const row of box.current?.children ?? []) {
      const el = row as HTMLElement, key = el.dataset.key!, was = before.get(key);
      now.set(key, el.offsetTop);
      if (was != null && was !== el.offsetTop && !still) el.animate([{ transform: `translateY(${was - el.offsetTop}px)` }, { transform: "none" }], { duration: 400, easing: "cubic-bezier(.2,.8,.2,1)" });
    }
    places.current = now;
  }, [pairs, all]);
  const why = {
    best: `The dates above, in order. Fare, plus ${money(dayOff)} for each day off work, minus ${money(dayThere)} for every 24 hours there. That gives a score, not a price, and the lowest wins.`,
    low: "The dates above, cheapest fare first.", off: "The dates above. Trips that use the least time off first, then the cheaper fare.",
  }[sort];
  const facts = (p: Priced) => {
    const f = formulaParts(p.pick, trip);
    if (sort === "best") return `${money(f.fare)} + ${money(f.off)} − ${money(f.there)} = ${score(f.total)}`;
    if (sort === "low") { const more = Math.round(p.pick.price) - Math.round(pairs[0].pick.price); return more ? `${money(more)} more than the cheapest` : "The cheapest that fits your rules"; }
    return plural(nights(p), "night");
  };
  return (
    <section aria-label="Ranked dates">
      <h2>{{ best: "Your dates, best first", low: "Your dates, cheapest first", off: "Your dates, fewest days off first" }[sort]}</h2>
      <p className="mt-1 text-sm text-muted">{why}</p>
      <ol className="ranked" ref={box}>
        {shown.map((p, i) => {
          const holiday = p.ret_holiday ?? p.depart_holiday;
          return (
            <li key={pairKey(p)} data-key={pairKey(p)}>
              <button type="button" className="rank-row" onClick={() => onOpen(pairKey(p))}>
                <span className="text-muted">{i + 1}</span>
                <span className="min-w-0">
                  <span className="whitespace-nowrap">{monthDay(p.depart)} to {monthDay(p.ret)}</span>
                  <span className="rank-air"><Tails codes={p.pick.carriers} />{airlinesOf(p.pick.carriers)}</span>
                  <span className="rank-facts">{facts(p)}</span>
                  <span className="rank-off phone">{daysOff(p.pick.pto_days)}{holiday && holiday !== "Day off" && `, ${holiday}`}</span>
                </span>
                <span className="rank-off">{daysOff(p.pick.pto_days)}{holiday && holiday !== "Day off" && <><br />{holiday}</>}</span>
                <span className="num">{money(p.pick.price)}{p.pick.confirmed && <small className="by-airline"><span className="sr-only">, </span>from the airline</small>}</span>
              </button>
            </li>
          );
        })}
      </ol>
      {pairs.length > TOP && <button type="button" className="link mt-3 text-sm" onClick={() => setAll(!all)}>{all ? `Show the top ${TOP}` : `Show all ${pairs.length}`}</button>}
    </section>
  );
}
