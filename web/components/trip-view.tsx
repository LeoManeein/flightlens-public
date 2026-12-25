"use client";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { DateBoard } from "@/components/date-board";
import { FlightsPanel, formulaParts, score } from "@/components/flights";
import { Button, FlipPrice, Pill, Tails, Technical } from "@/components/kit";
import { PriceHistory } from "@/components/price-history";
import { SearchBox } from "@/components/search-box";
import { ChecksRow, OneWayRow, QuotesRow, WatchedRow } from "@/components/trip-extras";
import { either } from "@/lib/airports";
import { api, ApiError, Budget, History, Offer, Pair, Results, RunSummary, SearchCost, Trip } from "@/lib/api";
import { ago, list, money, monthDay, nights, onMyClock, plural } from "@/lib/format";
import { notSearched, useTripJob, withCost } from "@/lib/jobs";
import { whenDaily } from "@/lib/search-times";
import { airlinesOf, daysOff, pairKey, pairState, range, routeText, rulesText, sourceText, targetText, watches, watchText } from "@/lib/trips";

type Sort = "best" | "low" | "off";
type Priced = Pair & { pick: NonNullable<Pair["pick"]> };
type Data = { trip: Trip; res: Results; hist: History; pairs: Pair[]; never: boolean };
const SORTS: Record<Sort, { name: string; top: string; order: (a: Priced, b: Priced) => number }> = {
  best: { name: "Best overall", top: "Your best match", order: (a, b) => a.pick.rank_cost - b.pick.rank_cost || a.pick.price - b.pick.price },
  low: { name: "Lowest price", top: "Lowest price", order: (a, b) => a.pick.price - b.pick.price || a.pick.rank_cost - b.pick.rank_cost },
  off: { name: "Fewest days off", top: "Fewest days off", order: (a, b) => a.pick.pto_days - b.pick.pto_days || a.pick.price - b.pick.price },
};
const TOP = 10;

/** A trip that was never searched has no results, so its dates come from the same date code the search uses. */
async function unsearchedPairs(trip: Trip): Promise<Pair[]> {
  if (!trip.dates.pairs.length && !(trip.dates.start && trip.dates.end)) return [];
  const { trips } = await api<{ trips: { depart: string; ret: string }[] }>("/api/trip-dates", { method: "POST", body: JSON.stringify(trip.dates) });
  return trips.map((t) => ({ ...t, status: "new", errors: [], options: [], needs_fare: [], rejected: [], depart_holiday: null, ret_holiday: null,
    pick: null, verified: null, older_check: null, same_home_price: null, n_passing: 0, n_needs_fare: 0, n_rejected: 0 }));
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
  const [sort, setSort] = useState<Sort>("best");
  const [picked, setPicked] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const [leave, setLeave] = useState<string | null>(null);  // only flights from this one of the trip's airports
  const [note, setNote] = useState<string | null>(null);
  const readout = useRef<HTMLDivElement>(null);
  const saves = useRef(Promise.resolve());
  const q = encodeURIComponent(name);

  const latest = useRef(0);
  const load = useCallback(() => {
    const mine = ++latest.current;  // an answer that arrives after a newer one is old news
    api<Budget>("/api/budget").then(setBudget).catch(() => {});
    api<SearchCost | null>(`/api/trips/${q}/search-cost`).then(setCost).catch(() => setCost(undefined));
    api<{ online: boolean | null }>("/api/home").then((h) => setHome(h.online)).catch(() => {});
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
  }, [q, leave]);
  const { job, done, error, run, follow, busy } = useTripJob(load);
  useEffect(() => {
    load();
    api<{ runs: RunSummary[] }>(`/api/jobs?limit=1&trip=${q}`).then(({ runs }) => { if (runs[0]?.status === "running") follow(runs[0]); }).catch(() => {});
  }, [load, follow, q]);

  const ranked = useMemo(() => (data?.pairs ?? []).filter((p): p is Priced => !!p.pick).sort(SORTS[sort].order), [data, sort]);

  if (!data) return (
    <div className="page">
      {problem === "missing" ? <div className="warn"><p className="font-medium">There’s no trip called “{name}”</p><p className="mt-1 text-sm text-muted">It may have been renamed or deleted.</p><Link href="/" className="btn mt-3">See your trips</Link></div>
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
  const best = [...ranked].sort(SORTS.best.order);
  const today = new Date().toLocaleDateString("en-CA");
  const choices = pairs.length + [...trip.outbound_dates, ...trip.inbound_dates].filter((d) => d >= today).length;

  // One save at a time, each on top of what is stored by then, so a second click never undoes the first.
  const changeWatch = (change: (watch: Trip["watch"]) => Trip["watch"]) => {
    saves.current = saves.current.then(async () => {
      try {
        const stored = await api<Trip>(`/api/trips/${q}`);
        await api(`/api/trips/${q}`, { method: "PUT", body: JSON.stringify({ ...stored, watch: change(stored.watch) }) });
        setNote(null);
        load();
      } catch { setNote("Couldn’t save your watched flights. Try again."); }
    });
  };
  const watching = (o: Offer) => trip.watch.some((w) => watches(w, o));
  const toggleWatch = (o: Offer) => {
    const [out, back] = o.itineraries;
    const others = (watch: Trip["watch"]) => watch.filter((w) => !watches(w, o));
    changeWatch(watching(o) ? others : (watch) => [...others(watch), {
      label: `${o.carriers.join("+")} ${out.depart.slice(5, 10)}–${(back ?? out).depart.slice(5, 10)}`,
      out_date: out.depart.slice(0, 10), out_flights: out.flights, ret_date: back ? back.depart.slice(0, 10) : null, ret_flights: back ? back.flights : [],
    }]);
  };
  const showFlights = (k: string) => {
    setPicked(k);
    setOpen(true);
    readout.current?.scrollIntoView({ block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  };
  const changeSort = (s: Sort) => { setSort(s); setPicked(null); };

  const roundTrips = trip.dates.pairs.length > 0 || !!(trip.dates.start && trip.dates.end) || hist.runs.some((r) => r.best_price != null || r.best_verified != null);
  const historyBody = (
    <>
      {roundTrips ? <PriceHistory runs={hist.runs} target={trip.target_price} /> : <p className="text-muted">Price history covers round trips, and this trip only has one-way dates.</p>}
      {res.reference.length > 0 && <p className="mt-2.5 text-sm text-muted">Older prices you noted, not current: {list(res.reference.map((r) => `${money(r.price)} (${r.description}${r.observed ? `, ${r.observed}` : ""})`))}.</p>}
    </>
  );
  const searchBox = (
    <SearchBox trip={trip} budget={budget} cost={cost} home={home} lastSearch={res.run?.started_at ?? null} dates={choices} job={job} done={done} error={error} busy={busy} onRun={(k) => run(name, k)}
      hasOptions={pairs.some((p) => p.options.length || p.needs_fare.length) || [...res.outbound_only, ...res.inbound_only].some((r) => r.options.length)} />
  );
  return (
    <div className="trip">
      {problem && <div role="alert" className="warn mb-4 flex flex-wrap items-center justify-between gap-3"><p className="font-medium">Couldn’t load the latest prices. These may be out of date.</p><Button onClick={load}>Try again</Button></div>}
      <div className="flex flex-wrap items-end justify-between gap-3.5">
        <div className="min-w-0 flex-[1_1_380px]">
          <p className="text-sm text-muted">
            {trip.name}, {either(trip.origin)} to {either(trip.destination)}. {rulesText(trip)} {trip.target_price != null && `Target ${money(trip.target_price)}. `}
            {trip.monitor.enabled ? `Searched every day${whenDaily(trip.monitor.times)}.` : "Searched only when you ask."}
          </p>
          <div className="mt-1 flex flex-wrap items-center gap-x-3.5 gap-y-1.5">
            <h1>{one ? `${city}, ${monthDay(pairs[0].depart)} to ${monthDay(pairs[0].ret)}` : pairs.length ? `When should you go to ${city}?` : choices ? `One-way flights, ${either(trip.origin)} and ${city}` : `${either(trip.origin)} to ${city}`}</h1>
            <Link href={`/edit?name=${q}`} className="link text-sm">Edit trip</Link>
          </div>
        </div>
        {ranked.length > 1 && (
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
      {current && key && (
        <Readout several={several} leave={leave} ref={readout} pair={current} never={never} rank={ranked.findIndex((p) => pairKey(p) === key) + 1} of={ranked.length} top={SORTS[sort].top} cost={cost}
          target={trip.target_price} open={open} busy={busy} onToggle={() => setOpen(!open)} onSearch={() => run(name, "search")} />
      )}
      {!pairs.length && choices === 0 && <p className="my-5 text-muted">This trip has no dates left to search. <Link href={`/edit?name=${q}`} className="link">Change the dates</Link></p>}
      {pairs.length > 1 && key && (
        <DateBoard pairs={pairs} current={key} top={top} never={never} hover={!open} onMove={setPicked} onPick={setPicked} />
      )}
      {open && current && !never && (
        <FlightsPanel key={`${key} ${leave}`} leave={leave} pair={current} trip={trip} res={res} rank={best.findIndex((p) => pairKey(p) === key) + 1 || null} watching={watching} onWatch={toggleWatch} onClose={() => setOpen(false)} onOutdated={() => { setPicked(key); load(); }} />
      )}
      {note && <p className="mt-3" role="alert">{note}</p>}

      {one && failed.length > 0 && !open && <Technical lines={failed[0].errors} />}
      {!one && failed.length > 0 && (
        <div className="warn mt-3.5 flex flex-wrap items-center justify-between gap-3">
          <div className="min-w-0">
            <p className="font-medium">{limited ? "Didn’t search" : "Couldn’t check"} {failed.length === pairs.length ? `any of the ${pairs.length} date choices` : `${failed.length} of ${pairs.length} date choices`}</p>
            <p className="text-sm text-muted">{limited ? <>They would go over this trip’s limit of paid searches, so their prices are unknown. <Link href={`/edit?name=${q}`} className="link">Change the limit or the dates</Link></> : "The search got no answer, so the price is unknown. There may be flights."}</p>
            <Technical lines={failed.flatMap((p) => p.errors.map((e) => `${range(p)}: ${e}`))} className="mt-1" />
          </div>
          {failed.length < pairs.length && !limited && <Button disabled={busy || cost === undefined} onClick={() => run(name, "search")}>{busy ? "Searching…" : withCost("Try again", cost)}</Button>}
        </div>
      )}

      <div className={`trip-columns ${ranked.length > 1 ? "" : "single"}`}>
        {ranked.length > 1 && <Ranked pairs={ranked} sort={sort} trip={trip} onOpen={showFlights} />}
        <div>
          {searchBox}
          {ranked.length > 1 && hist.runs.length > 1 && <div className="mt-7"><h2 className="mb-1.5">Price history</h2>{historyBody}</div>}
        </div>
      </div>

      <div className="rows mt-6">
        {!(ranked.length > 1 && hist.runs.length > 1) && (
          <details className="row-item"><summary><b>Price history</b><span>{roundTrips ? lastFound(hist) ?? "Starts with your first search" : "Round trips only"}</span></summary><div>{historyBody}</div></details>
        )}
        <OneWayRow trip={trip} res={res} busy={busy} cost={cost} onRetry={() => run(name, "search")} />
        <WatchedRow watched={res.watched} about={watchText(trip)} beat={res.price_to_beat} onStop={(i) => changeWatch((watch) => watch.filter((w) => JSON.stringify(w) !== JSON.stringify(trip.watch[i])))} />
        <QuotesRow trip={name} quotes={hist.quotes} beat={res.price_to_beat} onSaved={load} />
        <ChecksRow checks={res.verifications} about={watchText(trip)} watching={watching} onWatch={toggleWatch} />
      </div>
      <p className="mt-4 text-sm text-muted">
        Search prices come from Google Flights and don’t say who sells them. A confirmed price is the airline’s own fare that meets your carry-on rule. Always check the airline’s site before you book.
      </p>
    </div>
  );
}

function lastFound(hist: History): string | null {
  const last = [...hist.runs].reverse().find((r) => r.best_verified != null || r.best_price != null);
  return last ? `Last found ${money(last.best_verified ?? last.best_price)} on ${monthDay(onMyClock(last.started_at))}` : hist.runs.length ? "No price found yet" : null;
}

/** The selected dates at a glance. Price, days off and nights change together as you move across the board. */
function Readout({ ref, several, leave, pair, never, rank, of, top, cost, target, open, busy, onToggle, onSearch }: {
  ref: React.Ref<HTMLDivElement>; several: boolean; leave: string | null; pair: Pair; never: boolean; rank: number; of: number; top: string; cost: SearchCost | null | undefined; target: number | null; open: boolean; busy: boolean; onToggle: () => void; onSearch: () => void;
}) {
  const { pick, older_check: older } = pair;
  const state = never ? "new" : pairState(pair);
  const found = state === "failed" && pair.needs_fare.length + pair.rejected.length > 0;  // one search failed, another found flights
  const retry = <Button kind={found ? "" : "go"} disabled={busy || cost === undefined} onClick={onSearch}>{busy ? "Searching…" : withCost(never ? "Search now" : "Try again", cost)}</Button>;
  const view = <Button kind="go" aria-expanded={open} onClick={onToggle}>{open ? "Hide flights" : "View flights"}</Button>;
  const goal = pick && targetText(pick.price, target), under = !!pick && target != null && Math.round(pick.price) <= Math.round(target);
  const stay = plural(nights(pair), "night");
  const text = pick ? `${daysOff(pick.pto_days)}, ${stay}. ${pick.confirmed ? `Airline price confirmed ${ago(pick.at)}` : `Seller not confirmed. ${sourceText(pick.provider, pick.at)}`}`
    : { new: `${plural(nights(pair), "night")}. Not searched yet`, failed: found ? "One search for these dates failed. The flights found so far don’t meet every rule." : notSearched(pair.errors) ? "Not searched, to stay within this trip’s limit of paid searches." : "Couldn’t check these dates. There may be flights.",
        fare: "Flights fit, but only a pricier fare includes a carry-on. Confirming with the airline finds that price.", none: pair.status === "no_results" ? `The search worked and listed no flights${leave ? ` from ${leave}` : ""}.` : "Flights were found, but none meet every rule.", priced: "" }[state];
  return (
    <div className="readout" ref={ref}>
      <FlipPrice value={pick?.price} failed={state === "failed"} className="price" />
      <div className="min-w-0">
        <p className="text-lg leading-snug">{range(pair)}</p>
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
    best: `Fare, plus ${money(dayOff)} for each day off work, minus ${money(dayThere)} for every 24 hours there. That gives a score, not a price, and the lowest wins.`,
    low: "Cheapest fare first.", off: "Trips that use the least time off first, then the cheaper fare.",
  }[sort];
  const facts = (p: Priced) => {
    const f = formulaParts(p.pick, trip);
    if (sort === "best") return `${money(f.fare)} + ${money(f.off)} − ${money(f.there)} = ${score(f.total)}`;
    if (sort === "low") { const more = Math.round(p.pick.price) - Math.round(pairs[0].pick.price); return more ? `${money(more)} more than the cheapest` : "The cheapest that fits your rules"; }
    return plural(nights(p), "night");
  };
  return (
    <section aria-label="Ranked dates">
      <h2>Ranked for you</h2>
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
