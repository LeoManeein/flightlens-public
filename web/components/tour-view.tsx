"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { AirlineLink, BookLinks, checkText, FlightArc, usualBag } from "@/components/flights";
import { Airlines, Button, FlipPrice } from "@/components/kit";
import { PriceHistory } from "@/components/price-history";
import { WatchBox, WatchButton, WatchedItem } from "@/components/watching";
import { api, ApiError, problems, History, Itinerary, PickedPlan, Results, TourFlight, TourOption, TourStay, TourView, TourWatch, Trip } from "@/lib/api";
import { clock, day, longDur, money, monthDay, grouped, plural } from "@/lib/format";
import { whenRuns } from "@/lib/search-times";
import { landing, plainReason, sourceText, stopsText, targetText, watchPlanText } from "@/lib/trips";

const nameOf = (p: { city: string | null; code: string }) => p.city ?? p.code;
const at = (iso: string) => clock(iso.slice(0, 16));
const pickedOf = (f: TourFlight) => f.options.find((o) => o.key === f.picked) ?? null;
const confirmedOf = (o: TourOption) => !!o.check && o.check.price != null && !o.check.outdated;
/** The flight of an option this leg uses: a round trip has two. */
const flightOf = (o: TourOption, f: TourFlight) => o.itineraries[o.itineraries.length > 1 ? f.side : 0];
const both = (o: TourOption) => o.itineraries.length > 1;
const spend = (stops: TourStay[]) => stops.filter((s) => !s.through).map((s) => `${nameOf(s.place)} ${s.nights}`).join(", ");
const wayHome = (s: TourStay) => (!s.through ? "" : s.nights ? `, ${nameOf(s.place)} ${s.nights} on the way home` : `, home through ${nameOf(s.place)}`);
const FEW = 6;

const WHY: Record<Exclude<TourFlight["state"], "ok" | "own">, string> = {
  failed: "Couldn’t check. There may be flights, but the price is unknown",
  limited: "Not searched, to stay within this trip’s limit of paid searches",
  new: "Not searched yet",
  none: "No flight that day fits your rules",
  empty: "No flights listed that day",
};

/** What the search box needs to know about the plan on the page. `picked`: what "verify" confirms; without it, the cheapest plan. */
type BoxPlan = { checks: number; dates: number; hasOptions: boolean; plan: { checks: number; watching: boolean; shown: boolean; loading: boolean }; picked?: PickedPlan };

/** A trip with several stops: the cheapest ways to spend the nights, and one flight for each leg. */
export function TourPage({ trip, res, hist, searchBox, warning }: {
  trip: Trip; res: Results; hist: History; searchBox: (p: BoxPlan) => React.ReactNode; warning: React.ReactNode;
}) {
  const [data, setData] = useState<TourView | null>(null), [lost, setLost] = useState(false), [tries, setTries] = useState(0);
  const [plan, setPlan] = useState<string | null>(null);  // null: the cheapest
  const [picks, setPicks] = useState<Record<number, string>>({});  // by the number of a leg → flight
  const [loaded, setLoaded] = useState<{ plan: string | null; picks: Record<number, string> } | null>(null);  // what the page shows; while it differs, another plan is loading
  const [open, setOpen] = useState<number | null>(null);
  const [saving, setSaving] = useState(false), [unsaved, setUnsaved] = useState<string | null>(null);  // changing what is watched
  const name = encodeURIComponent(trip.name);
  useEffect(() => {
    let live = true;
    const q = new URLSearchParams(plan ? { plan } : {});
    new Set(Object.values(picks)).forEach((k) => q.append("pick", k));
    api<TourView>(`/api/trips/${name}/tour?${q}`).then((d) => { if (live) { setData(d); setLoaded({ plan, picks }); setLost(false); } }).catch(() => { if (live) setLost(true); });
    return () => { live = false; };
    // `res` changes with each load, and prices and rules only with it.
  }, [name, plan, picks, res, tries]);

  const head = (
    <p className="text-sm text-muted wrap-anywhere">{trip.name}. {trip.target_price != null && `Target ${money(trip.target_price)}. `}{trip.monitor.enabled ? `Searched ${whenRuns(trip.monitor)}.` : "Searched only when you ask."}</p>
  );
  if (!data) return <div className="trip">{head}{lost ? <p role="alert" className="mt-3">Couldn’t load this trip. <button type="button" className="link" onClick={() => setTries(tries + 1)}>Try again</button></p> : <p className="mt-3 text-muted" role="status">Loading this trip…</p>}</div>;

  const loading = loaded?.plan !== plan || loaded.picks !== picks;
  const { chosen, plans, searches } = data, flights = chosen.flights;
  const bought = flights.map(pickedOf).filter((o, i, all) => o !== null && all.findIndex((x) => x?.key === o.key) === i) as TourOption[], legs = flights.filter((f) => f.state !== "own").length;
  const unknown = flights.some((f) => f.state === "failed" || f.state === "limited"), changed = Object.keys(picks).length > 0;
  const choose = (id: string) => { setPlan(id); setPicks({}); setOpen(null); };
  // A round trip is picked for both of its flights at once, and picking one of them alone undoes it.
  const pick = (i: number, o: TourOption) => {
    const next = { ...picks }, end = flights.length - 1;
    if (both(o) || (i === 0 || i === end) && Object.values(picks).some((k) => k === picks[end] && k === picks[0])) { delete next[0]; delete next[end]; }
    if (both(o)) next[0] = next[end] = o.key;
    else next[i] = o.key;
    setPicks(next);
  };
  // The rule covers two separate flights, so neither of them can say it is the one that breaks it.
  const from = flights[0] && pickedOf(flights[0])?.itineraries[0].origin, home = flights[flights.length - 1].options.filter((o) => o.fits);
  const wrongHome = trip.prefs.same_home_airport && !!from && home.length > 0 && home.every((o) => o.itineraries[o.itineraries.length - 1].destination !== from);
  const places = [...new Set(chosen.stays.map((s) => nameOf(s.place)))];
  const goal = chosen.price != null ? targetText(chosen.price, trip.target_price) : null;
  const unsure = bought.find((o) => !confirmedOf(o));
  const through = chosen.stays[chosen.stays.length - 1].through ? chosen.stays[0] : null, moves = !!(trip.tour?.flex_days || trip.tour?.leave_until || trip.tour?.back_until);
  const missed = searches.failed + searches.limited;
  const paidFor = (some: TourOption[]) => some.reduce((n, o) => n + 2 * o.itineraries.length, 0);
  const picked = data.run && chosen.price != null && !chosen.conflict && bought.length && chosen.leave >= new Date().toLocaleDateString("en-CA") ? { plan: chosen.id, tickets: bought.map((o) => o.key) } : undefined;
  const change = async (to: PickedPlan | null) => {
    setSaving(true);
    try {
      await api(`/api/trips/${name}/tour/watch`, to ? { method: "PUT", body: JSON.stringify(to) } : { method: "DELETE" });
      setUnsaved(null);
      setTries((n) => n + 1);
    } catch (e) {
      setUnsaved(e instanceof ApiError && e.status === 409 ? problems(e)[0] : "Couldn’t save that. Try again.");
    }
    setSaving(false);
  };
  const show = (w: TourWatch) => { setPlan(w.plan); setPicks(Object.fromEntries(w.picks.flatMap((k, i) => (k ? [[i, k]] : [])))); setOpen(null); };
  return (
    <div className="trip">
      {lost ? <div role="alert" className="warn mb-4 flex flex-wrap items-center justify-between gap-3"><p className="font-medium">Couldn’t load these flights and prices. The ones below are from before, and may be out of date.</p><Button onClick={() => setTries(tries + 1)}>Try again</Button></div> : warning}
      <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-2">
        <div className="min-w-0 flex-[1_1_320px]">
          {head}
          <div className="mt-1 flex flex-wrap items-center gap-x-3.5 gap-y-1.5">
            <h1>{places.join(", ")}</h1>
            <Link href={`/edit?name=${name}`} className="link text-sm">Edit trip</Link>
          </div>
        </div>
        <div>
          <div aria-live="polite">
          <FlipPrice value={chosen.price} failed={unknown} className="price" />
          <p className="text-sm text-muted">{chosen.price != null ? `${bought.length > 1 ? `All flights, in ${plural(bought.length, "ticket")}` : plural(bought.length, "ticket")}. ${bought.length > 0 && bought.every(confirmedOf) ? "Airline prices confirmed" : "Sellers not confirmed"}` : data.run ? "One or more flights have no price" : "Not searched yet"}</p>
          {goal && <p className={`text-sm ${chosen.price! <= trip.target_price! ? "font-medium text-hot" : ""}`}>{goal}</p>}
          </div>
          {picked && !chosen.watched && <WatchButton what="this plan" instead={!!data.watch} className="mt-2.5" disabled={saving || loading} onClick={() => change(picked)} />}
        </div>
      </div>
      {unsaved && <p role="alert" className="warn mt-3.5">{unsaved}</p>}
      {data.watch && <Watching w={data.watch} trip={trip} shown={chosen.watched} busy={saving} onShow={show} onStop={() => change(null)} />}

      {data.n_plans > 1 && plans.length > 0 && (
        <div className="mt-4">
          <p className="label">Cheapest ways to spend your nights, from {data.n_priced < data.n_plans && `${grouped(data.n_priced)} of `}{grouped(data.n_plans)} plans{data.highest != null && data.highest > plans[0].price && `. The dearest costs ${money(data.highest)}`}{data.n_short > 0 && `. ${data.n_short === 1 ? "1 more has a price but cuts" : `${grouped(data.n_short)} more have prices but cut`} a stay short`}</p>
          <div className="plans" role="group" aria-label="Ways to spend your nights">
            {plans.map((p) => (
              <button key={p.id} type="button" className={`cell ${p === plans[0] ? "top" : ""}`} aria-pressed={p.id === chosen.id} onClick={() => choose(p.id)}>
                <span className="cell-dates always">{spend(p.stops)}{wayHome(p.stops[p.stops.length - 1])}{moves && <small>{monthDay(p.leave)} to {monthDay(p.back)}</small>}</span><span className="num">{money(p.price)}</span>
              </button>
            ))}
          </div>
        </div>
      )}
      {data.run && missed + searches.missing > 0 && (
        <p className="warn mt-3.5">{[searches.failed > 0 && `${searches.failed} of ${searches.total} searches got no answer`, searches.limited > 0 && `${searches.limited} of ${searches.total} weren’t searched, to stay within the limit of paid searches`,
          searches.missing > 0 && `${searches.missing} of ${searches.total} haven’t been searched since you changed the trip`].filter(Boolean).join(". ")}. Those prices are unknown{plans.length > 0 && data.n_priced < data.n_plans && ", so there may be a cheaper plan"}.</p>
      )}
      {chosen.conflict && (
        <p role="alert" className="warn mt-3.5">These flights don’t connect. Leave at least 3 hours between landing and the next flight, because they’re separate tickets.{" "}
          {changed && <button type="button" className="link" onClick={() => setPicks({})}>Back to the cheapest that do</button>}</p>
      )}

      {through && chosen.saves_through != null && !changed && <p className="mt-3 text-sm">Going home through {nameOf(through.place)} saves {money(chosen.saves_through)} over flying straight home from {nameOf(chosen.stays[chosen.stays.length - 2].place)}.</p>}

      <section className="flights" aria-label="Your flights">
        {flights.map((f, i) => (
          <Leg key={i} f={f} none={wrongHome && i === flights.length - 1 ? `No flight that fits your rules lands back at ${from}` : "No flight connects"} open={open === i} onToggle={() => setOpen(open === i ? null : i)} onPick={(o) => pick(i, o)}>
            {i < chosen.stays.length && <Stay stay={chosen.stays[i]} from={arrival(f)} next={flights[i + 1]} landed={pickedOf(f) && flightOf(pickedOf(f)!, f)} />}
          </Leg>
        ))}
      </section>
      {changed && !chosen.conflict && !chosen.watched && <p className="mt-2 text-sm">You changed a flight. <button type="button" className="link" onClick={() => setPicks({})}>Back to the cheapest</button></p>}

      <div className="tour-columns">
        <section>
          <h2>What you buy</h2>
          {!bought.length && <p className="mt-1 text-muted">{legs ? "Flights show up here once they have a price." : "Nothing. You’re getting everywhere yourself."}</p>}
          {unsure && <p className="mb-2 text-sm text-muted">Seller not confirmed{bought.some(confirmedOf) && " unless it says so"}. {sourceText(unsure.provider, unsure.observed_at)}.</p>}
          {bought.map((o) => <Ticket key={o.key} o={o} />)}
          {bought.length > 0 && <p className="mt-2 text-sm text-muted">Separate tickets: a delay on one doesn’t protect the next. Check each price on the seller’s site before you book.</p>}
        </section>
        <div>
          {searchBox({ checks: data.run_checks ?? 2 * legs, dates: searches.total, hasOptions: !!picked || data.confirmable, picked,
            plan: { checks: paidFor(bought), watching: !!data.watch && data.watch.price != null && !data.watch.left, shown: !!picked, loading } })}
          <h2 className="mt-7 mb-1.5">Lowest total in each search</h2>
          <PriceHistory runs={hist.runs} target={trip.target_price} />
        </div>
      </div>
    </div>
  );
}

/** Why a watched plan has no total. */
function noTotal(w: TourWatch): string {
  const name = (t: TourWatch["tickets"][number]) => `${t.from} to ${t.to} on ${monthDay(t.day)}`, is = (s: string) => w.tickets.filter((t) => t.state === s).map(name).join(" and ");
  if (w.left) return "It has started, so its price isn’t checked any more.";
  if (!w.plan || is("left_out")) return "You changed the trip, and it no longer searches these flights.";
  if (w.conflict) return "The flight times changed, and these flights don’t connect any more.";
  if (is("failed")) return `Couldn’t check ${is("failed")}, so the total is unknown.`;
  if (is("limited")) return `${is("limited")} wasn’t searched, to stay within the limit of paid searches, so the total is unknown.`;
  if (is("new")) return `${is("new")} hasn’t been searched since you changed the trip.`;
  return `The latest search didn’t list ${is("empty")}, so the total is unknown.`;
}

/** The plan someone watches, whichever plan the page shows. */
function Watching({ w, trip, shown, busy, onShow, onStop }: { w: TourWatch; trip: Trip; shown: boolean; busy: boolean; onShow: (w: TourWatch) => void; onStop: () => void }) {
  const ends = `${monthDay(w.leave)} to ${monthDay(w.back)}`, off = w.price != null && w.confirmed && w.first != null ? Math.round(w.price) - Math.round(w.first) : 0;
  return (
    <WatchBox label="The plan you watch" about={w.left ? null : watchPlanText(trip, w.checks)}>
      <WatchedItem busy={busy} onStop={onStop} onShow={!shown && w.price != null ? () => onShow(w) : undefined} title={<><b className="font-medium">{shown ? "You’re watching this plan" : "You’re watching"}</b>{!shown && `: ${w.stops.length ? `${spend(w.stops)}${wayHome(w.stops[w.stops.length - 1])}, ` : ""}${ends}`}</>}>
        <p className="text-sm">{w.price == null || w.left ? noTotal(w) : <>{money(w.price)}, {w.confirmed ? "confirmed by the airlines" : "not confirmed by the airlines yet"}{off !== 0 && `. ${off < 0 ? "Down" : "Up"} ${money(Math.abs(off))} since they first confirmed it`}.</>}</p>
      </WatchedItem>
    </WatchBox>
  );
}

/** When the traveler gets there: the flight's landing, or only the day when they go by themselves or no flight is known. */
function arrival(f: TourFlight): string {
  const o = pickedOf(f);
  return o ? flightOf(o, f).arrive : f.lands;
}

/** The time in one place, between two legs. */
function Stay({ stay, from, next: to, landed }: { stay: TourStay; from: string; next: TourFlight; landed: Itinerary | null }) {
  const picked = pickedOf(to), next = picked && flightOf(picked, to), leaves = next?.depart ?? to.day;
  const place = nameOf(stay.place), known = from.length > 10 && leaves.length > 10;
  const hours = known ? Math.round((Date.parse(leaves) - Date.parse(from)) / 36e5) : null;
  const here = landed?.destination, there = next?.origin;
  return (
    <div className="stay-strip">
      <p><b>{stay.nights > 0 ? `${plural(stay.nights, "night")} in ${place}` : hours != null && hours > 0 ? `About ${plural(hours, "hour")} in ${place}` : `Same day in ${place}`}</b>{stay.nights > 0 && `, ${day(from)} to ${day(leaves)}`}{stay.through && ", on the way home"}</p>
      {stay.nights < stay.asked && <p>Shorter than the {plural(stay.asked, "night")} you asked for, because of when these flights land.</p>}
      {here && there && here !== there && <p>You land at {here} and leave from {there}. Getting between them isn’t in the price.</p>}
    </div>
  );
}

function Leg({ f, none, open, onToggle, onPick, children }: { f: TourFlight; none: string; open: boolean; onToggle: () => void; onPick: (o: TourOption) => void; children: React.ReactNode }) {
  const [all, setAll] = useState(false);
  const o = pickedOf(f), it = o && flightOf(o, f), route = `${nameOf(f.from)} to ${nameOf(f.to)}`;
  if (f.state === "own") return <><div className="booked-leg"><p className="font-medium">{route}, on your own</p><p className="text-sm text-muted">{day(f.day)}{f.lands !== f.day && ", arriving the next day"}. Not searched and not in the price.</p></div>{children}</>;
  const cheaper = o && confirmedOf(o) ? f.options.find((r) => r.fits && both(r) === both(o) && !confirmedOf(r) && Math.round(r.price) < Math.round(o.price)) : null;
  const mixed = f.options.some(both) && !f.options.every(both);
  // The price of a round trip doesn't compare with that of one flight, so the kind that is picked comes first.
  const rows = mixed ? [...f.options].sort((a, b) => Number(both(b) === !!(o && both(o))) - Number(both(a) === !!(o && both(o)))) : f.options, shown = all || rows.length <= FEW + 1 ? rows : rows.filter((r, i) => i < FEW || r.key === f.picked);
  // One flight can be sold in several round trips. It is still one flight.
  const others = new Set(rows.map((r) => flightOf(r, f)).map((x) => `${x.flights.join()} ${x.depart}`)).size - (o ? 1 : 0), change = o ? "Change flight" : "See flights";
  const more = !o ? plural(others, "flight") : `${others ? `${plural(others, "other flight")}, price` : rows.length > 1 ? "Other tickets, price" : "Price"} history`;
  return (
    <>
      <div className="tour-leg">
        <div className="tour-row">
          <h3>{route}</h3>
          {o && (both(o) && f.side ? <p className="text-sm text-muted">In the round trip</p> : <p className="num text-[22px]">{money(o.price)}{both(o) && <small className="text-[13px] font-normal text-muted"> round trip</small>}</p>)}
        </div>
        {it ? <FlightArc it={it} /> : <p>{day(f.day)}. <span className="font-medium">{f.state === "ok" ? none : WHY[f.state]}.</span></p>}
        {cheaper && <p className="text-sm">Also found: {money(cheaper.price)} at {at(flightOf(cheaper, f).depart)}, seller not confirmed</p>}
        {rows.length > 0 && <button type="button" className="leg-more" aria-expanded={open} aria-label={`${change}, ${route}. ${more}`} onClick={onToggle}><b>{change}</b><span>{more}</span></button>}
        {open && (
          <div className="mt-2 grid gap-x-10 gap-y-6 md:grid-cols-2">
          <div>
            <h3>{o ? "Pick another flight" : "Flights that day"}</h3>
            <ul className="pick-list">
              {shown.map((r) => {
                const x = flightOf(r, f), other = both(r) ? r.itineraries[1 - f.side] : null;
                return (
                  <li key={r.key}>
                    <button type="button" className="pick-row" aria-pressed={r.key === f.picked} onClick={() => onPick(r)}>
                      <span className="min-w-0">
                        <span className="pick-time">{at(x.depart)} to {at(x.arrive)}{landing(x) && <small> {landing(x)}</small>}</span>
                        <span className="pick-air"><Airlines codes={x.carriers} />, {x.origin} to {x.destination}, {x.stops ? stopsText(x) : "nonstop"}, {longDur(x.duration_min)}</span>
                        {mixed && !other && <span className="pick-air">One way. The flight {f.side ? "there" : "home"} is then its own ticket</span>}
                        {other && <span className="pick-air">Round trip, {f.side ? "out" : "home"} {monthDay(other.depart)}, {at(other.depart)} to {at(other.arrive)}</span>}
                        {r.reasons?.map((why) => <span key={why} className="pick-air text-ink">{plainReason(why)}</span>)}
                      </span>
                      <span className="num">{money(r.price)}</span>
                    </button>
                  </li>
                );
              })}
            </ul>
            {rows.length > FEW + 1 && <button type="button" className="link mt-2 text-sm" aria-expanded={all} onClick={() => setAll(!all)}>{all ? "Show only the cheapest" : `Show all ${rows.length}`}</button>}
          </div>
          {o && <div>
            <h3 className="mb-1">{both(o) ? "Price of this round trip" : "Price of this flight"}</h3>
            <PriceHistory flights={both(o) ? "these flights" : "this flight"} target={null} runs={f.history.map((h) => ({ id: h.id, started_at: h.started_at, best_price: h.price, best_verified: h.airline, failed: h.unknown, dates_failed: 0 }))} />
          </div>}
          </div>
        )}
      </div>
      {children}
    </>
  );
}

/** One of the separate tickets: its price and where to buy it. The flight itself is described above. */
function Ticket({ o }: { o: TourOption }) {
  const it = o.itineraries[0], c = o.check, book = confirmedOf(o) ? c?.book ?? [] : [];
  return (
    <div className="ticket !py-2.5">
      <div className="flex flex-wrap items-center justify-between gap-x-4">
        <p><b className="font-medium">{it.origin} to {it.destination}</b>{both(o) && " and back"}, {o.itineraries.map((i) => monthDay(i.depart)).join(" and ")} <span className="text-sm text-muted">{o.itineraries.flatMap((i) => i.flights).join(", ")}</span></p>
        <p className="flex items-baseline gap-4"><BookLinks offer={o} /><span className="num text-[20px]">{money(o.price)}</span></p>
      </div>
      {o.carry_on === "excluded" && !confirmedOf(o) && <p className="text-sm text-muted">{usualBag(o.carry_on)}.</p>}
      {c && <p className="text-sm">{checkText(c)}.</p>}
      {book.length > 0 && <div className="mt-2 flex flex-wrap gap-2">{book.map((b) => <AirlineLink key={b.token} seller={b.seller} token={b.token} date={null} />)}</div>}
    </div>
  );
}
