"use client";
import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import { Airlines, Button, Pill, Technical } from "@/components/kit";
import { PriceHistory } from "@/components/price-history";
import { WatchButton } from "@/components/watching";
import { operatorsOf } from "@/lib/airlines";
import { api, FlightRow, Flights, Itinerary, Offer, OfferCheck, Pair, PairPrice, Results, Trip, Verification } from "@/lib/api";
import { ago, clock, day, longDur, money, monthDay, nights, onMyClock, pastDay, plural } from "@/lib/format";
import { airlinesOf, daysOff, fareText, landing, plainReason, range, sourceText, stopsText, timeZoneText, watchText } from "@/lib/trips";

/** The airline's own price while it is current, else the search's. */
export const nowPrice = (o: Offer) => (o.check?.price != null && !o.check.outdated ? o.check.price : o.price);
/** The flights on the page, and the cheapest way to buy them now. Null: no price now. */
export type Shown = { key: string; offer: Offer | null; loading?: boolean };  // loading: others were picked, and these are still on the page
const optionKey = (o: Offer) => o.key + o.ticketing;
export const ticketText = (o: Offer) => (o.itineraries.length < 2 ? "One-way ticket" : o.ticketing === "single_ticket" ? "One ticket" : "Two separate tickets");
const BAG: Record<string, string> = { included: "Carry-on included", excluded: "No carry-on at this price", unknown: "Carry-on not confirmed" };
export const bagText = (value?: string) => BAG[value ?? "unknown"] ?? BAG.unknown;
/** A search doesn't say what a fare includes. This is what the airline's lowest fare usually comes with. */
export const usualBag = (value?: string) => ({ included: "Carry-on usually included, not confirmed", excluded: "Usually no carry-on at this price" })[value ?? ""] ?? BAG.unknown;

/** Google Flights' page for these exact flights: every seller, airline and agencies. */
export function BookLinks({ offer, button = false }: { offer: Offer; button?: boolean }) {
  if (!offer.links?.length) return null;
  return (
    <span className="inline-flex flex-wrap gap-x-3 gap-y-2">
      {offer.links.map((l, i) => {
        const it = offer.itineraries[i];
        return (
          <a key={l.url} href={l.url} target="_blank" rel="noopener noreferrer" title={`Open ${l.label} on Google Flights`} className={button ? "btn" : "link text-sm"}>
            {button ? `Google Flights${offer.links.length > 1 && it ? `, ${monthDay(it.depart)}` : ""}` : offer.links.length > 1 && it ? `${airlinesOf(it.carriers)}, ${monthDay(it.depart)}` : "See sellers"}
            <span aria-hidden> ↗</span><span className="sr-only">{!button && " on Google Flights"}, opens a new tab</span>
          </a>
        );
      })}
    </span>
  );
}

const Time = ({ iso, note }: { iso: string; note?: string }) => {
  const [time, half] = clock(iso.slice(0, 16)).split(" ");
  return <p className="num">{time.includes(":") ? time : `${time}:00`}<small> {half}</small>{note ? <small className="landing"> {note}</small> : null}</p>;
};

/** One direction: local times at each end, the length of the trip on the arc, stops below it. */
export function FlightArc({ it, names = {} }: { it: Itinerary; names?: Record<string, string> }) {
  const operators = operatorsOf(it.carriers);
  const airport = (code: string) => <p className="text-sm text-muted"><span className="text-ink">{code}</span> {names[code] ?? ""}</p>;
  return (
    <div className="leg">
      <div>
        <p className="font-medium">{day(it.depart)}</p>
        <p className="text-sm text-muted"><Airlines codes={it.carriers} /><br /> <span>{it.flights.join(", ")}</span>{operators.length > 0 && <>, operated by {operators.join(", ")}</>}</p>
      </div>
      <div><Time iso={it.depart} />{airport(it.origin)}</div>
      <div className="path">
        <svg aria-hidden viewBox="0 0 100 34" preserveAspectRatio="none">
          <path d="M0 30Q50 -6 100 30" fill="none" stroke="var(--ink)" strokeWidth="1.8" vectorEffect="non-scaling-stroke" />
        </svg>
        <span className="length">{longDur(it.duration_min)}</span>
        <span className="stops-text"><span className="phone font-medium text-ink">{longDur(it.duration_min)}, </span>{it.stops ? `${plural(it.stops, "stop")}${it.via.length ? `, ${it.via.join(", ")}` : ""}` : "Nonstop"}</span>
      </div>
      <div><Time iso={it.arrive} note={landing(it)} />{airport(it.destination)}</div>
    </div>
  );
}

/** Says so when the way home uses other airports than the way out. */
function OtherAirport({ offer, names, same }: { offer: Offer; names: Record<string, string>; same: number | null }) {
  const [out, back] = offer.itineraries;
  if (!back || (back.destination === out.origin && back.origin === out.destination)) return null;
  const name = (code: string) => names[code] ?? code;
  return (
    <div className="warn mt-3">
      {back.destination !== out.origin && <>
        <p className="font-medium">You leave from {name(out.origin)} and land back at {name(back.destination)}.</p>
        <p className="text-sm text-muted">{same != null ? `The lowest price that comes home to the airport it left from, on these dates, is ${money(same)}.` : "No flights found on these dates come home to the airport they left from."}</p>
      </>}
      {back.origin !== out.destination && <>
        <p className="font-medium">You land at {name(out.destination)} and fly home from {name(back.origin)}.</p>
        <p className="text-sm text-muted">Getting from one to the other isn’t in the price.</p>
      </>}
    </div>
  );
}

/** Every seller a check found. Only the airline's own fares count as airline prices. */
export function Sellers({ v }: { v: Verification }) {
  return (
    <>
      {v.tickets.map((t, i) => (
        <div key={i} className="mt-2">
          {v.tickets.length > 1 && <p className="text-sm font-medium">{t.flights.join(", ")}</p>}
          {!t.found && <p className="text-sm text-muted">These flights weren’t in the seller list.</p>}
          {[...t.quotes].sort((a, b) => a.price - b.price).map((q, j) => {
            const used = t.chosen && q.seller === t.chosen.seller && q.price === t.chosen.price && q.fare_name === t.chosen.fare_name;
            return (
              <div key={j} className="offer-row two">
                <span className={used ? "font-medium" : ""}>
                  {fareText(`${q.seller} ${q.fare_name ?? ""}`.trim())} <span className="tag">{q.airline_direct ? "Airline" : "Travel agency"}</span><br />
                  <span className="text-sm font-normal text-muted">{bagText(q.carry_on)}{used ? ". The price used" : ""}</span>
                </span>
                <span className="num">{money(q.price)}</span>
              </div>
            );
          })}
        </div>
      ))}
    </>
  );
}

export function checkText(c: OfferCheck): string {
  if (c.status === "verified" && c.price != null) return c.outdated
    ? `Airline price was ${money(c.price)}, ${ago(c.checked_at)}. Probably out of date, because the lowest fare is higher now`
    : `Airline price ${money(c.price)}${c.fares ? ` (${fareText(c.fares)})` : ""}, confirmed ${ago(c.checked_at)}${c.carry_on ? `. ${bagText(c.carry_on)}` : ""}`;
  return `${CHECK_TEXT[c.status] ?? "Seller not confirmed"}, ${ago(c.checked_at)}`;
}
export const CHECK_TEXT: Record<string, string> = {
  verified: "Airline price confirmed", no_qualifying_fare: "No airline fare that fits your carry-on rule", not_found: "Seller check didn’t find these flights",
  source_error: "Couldn’t check the seller",
};

export function OfferRow({ offer, price = offer.price, children }: { offer: Offer; price?: number; children?: React.ReactNode }) {
  return (
    <div className="offer-row">
      <span className="num">{money(price)}</span>
      <div className="min-w-0">
        <p><Airlines codes={offer.carriers} /></p>
        {offer.itineraries.map((it, i) => (
          <p key={i} className="text-sm text-muted">
            <b className="text-base font-medium text-ink">{clock(it.depart.slice(0, 16))} to {clock(it.arrive.slice(0, 16))}{landing(it) && `, ${landing(it)}`}</b><br />
            {day(it.depart)}, {it.origin} to {it.destination}. {stopsText(it)}, {longDur(it.duration_min)}. {it.flights.join(", ")}
          </p>
        ))}
        {children ?? (
          <p className="text-sm text-muted">
            {ticketText(offer)}. {usualBag(offer.carry_on)}. {offer.pto_days != null && `${daysOff(offer.pto_days)}${offer.itineraries[1] ? `, ${plural(nights({ depart: offer.itineraries[0].depart.slice(0, 10), ret: offer.itineraries[1].depart.slice(0, 10) }), "night")}` : ""}. `}
            {sourceText(offer.provider, offer.observed_at)}.
          </p>
        )}
        {offer.check && <p className="text-sm">{checkText(offer.check)}.</p>}
        {offer.reasons?.map((r, i) => <p key={i} className="text-sm">{plainReason(r)}.</p>)}
      </div>
      <BookLinks offer={offer} />
    </div>
  );
}

/** Opens the fare on the airline's own site, through the redirect Google gives for it. It only works as a form. */
export function AirlineLink({ seller, token, date }: { seller: string; token: string; date: string | null }) {
  return (
    <form method="post" action="https://www.google.com/travel/clk/f" target="_blank" rel="noopener">
      <input type="hidden" name="u" value={token} />
      <Button type="submit" kind="go">Open on {seller}’s site{date && `, ${monthDay(date)}`}<span aria-hidden> ↗</span><span className="sr-only">, opens a new tab</span></Button>
    </form>
  );
}

const FEW = 5;

/** One direction's flights in the order they leave. Beyond a few, the cheapest are listed first. */
export function FlightList({ step, title, note, rows, picked, places, onPick }: {
  step?: number; title: string; note: string; rows: FlightRow[]; picked: string; places: boolean; onPick: (key: string) => void;
}) {
  const [all, setAll] = useState(false);
  const now = rows.filter((r) => r.price != null && r.group !== "breaks"), broken = rows.filter((r) => r.price != null && r.group === "breaks");
  const old = rows.filter((r) => r.price == null);
  const cheap = [...now].sort((a, b) => a.price! - b.price!), few = new Set(cheap.slice(0, FEW).map((r) => r.key));
  const shown = all || now.length <= FEW + 1 ? now : now.filter((r) => few.has(r.key) || r.key === picked);
  const plain = cheap.filter((r) => !r.needs_fare), low = plain.length > 1 && plain[0].price! < plain[plain.length - 1].price! ? plain[0].price : null;
  const list = (some: FlightRow[], long = false) => (
    <ul className={`pick-list ${long ? "long" : ""}`}>
      {some.map((r) => (
        <li key={r.key}>
          <button type="button" className="pick-row" aria-pressed={r.key === picked} onClick={() => onPick(r.key)}>
            <span className="min-w-0">
              <span className="pick-time">{clock(r.flight.depart.slice(0, 16))} to {clock(r.flight.arrive.slice(0, 16))}{landing(r.flight) && <small> {landing(r.flight)}</small>}</span>
              <span className="pick-air"><Airlines codes={r.flight.carriers} />{places && `, ${r.flight.origin} to ${r.flight.destination}`}, {r.flight.stops ? stopsText(r.flight) : "nonstop"}, {longDur(r.flight.duration_min)}</span>
              {r.needs_fare && <span className="pick-air">Needs a pricier fare for a carry-on</span>}
              {r.reasons.filter((x) => r.group === "breaks" && !/carry-on/.test(x)).map((x) => <span key={x} className="pick-air text-ink">{plainReason(x)}</span>)}
            </span>
            <span className="text-right">
              {r.price != null ? <span className="num">{money(r.price)}</span> : <span className="text-muted">was {money(r.was?.price)}</span>}
              {r.price != null && r.price === low && !r.needs_fare && r.group !== "breaks" && <span className="pick-air">Lowest</span>}
              {r.price == null && r.was && <span className="pick-air">{pastDay(onMyClock(r.was.at))}</span>}
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
  const more = (label: string, some: FlightRow[]) => some.length > 0 && (
    <details className="tech mt-2" open={!now.length || some.some((r) => r.key === picked) || undefined}><summary>{label}</summary>{list(some)}</details>
  );
  return (
    <section aria-label={title}>
      <h3>{step && <span className="text-muted">{step} </span>}{title}</h3>
      <p className="text-sm text-muted">{note}</p>
      {list(shown, all)}
      {now.length > FEW + 1 && <button type="button" className="link mt-2 text-sm" aria-expanded={all} onClick={() => setAll(!all)}>{all ? "Show only the cheapest" : `Show all ${now.length}`}</button>}
      {more(`${plural(old.length, "flight")} from earlier searches, no price now`, old)}
      {more(`${plural(broken.length, "flight")} that ${broken.length === 1 ? "breaks" : "break"} a rule`, broken)}
    </section>
  );
}

/** One way to buy the picked flights: the price, how sure it is, and where to buy. */
export function Ticket({ offer, all }: { offer: Offer; all?: Verification }) {
  const c = offer.check, airline = c?.price != null && !c.outdated ? c.price : null;
  return (
    <div className="ticket">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4">
        <p className="font-medium">{ticketText(offer)}</p>
        <p><span className="num text-[26px]">{money(airline ?? offer.price)}</span></p>
      </div>
      <p className="text-sm">{c && c.price != null && !c.outdated
        ? `Airline price${c.fares ? ` (${fareText(c.fares)})` : ""}, confirmed ${ago(c.checked_at)}. ${bagText(c.carry_on)}.`
        : `Seller not confirmed. ${sourceText(offer.provider, offer.observed_at)}. ${usualBag(offer.carry_on)}.`}</p>
      {airline != null && Math.round(airline) !== Math.round(offer.price) && <p className="text-sm text-muted">The search shows {money(offer.price)}, seller not confirmed.{offer.carry_on === "excluded" && " That fare usually has no carry-on."}</p>}
      {c && airline == null && <p className="text-sm">{checkText(c)}.</p>}
      {offer.ticketing === "separate_tickets" && <p className="text-sm text-muted">You buy each flight on its own, so a delay on one doesn’t protect the other.</p>}
      {offer.reasons?.filter((r) => airline == null || !/carry-on/.test(r)).map((r) => <p key={r} className="text-sm">{plainReason(r)}.</p>)}
      <div className="mt-2 flex flex-wrap gap-2">
        {airline != null && c?.book?.map((b) => <AirlineLink key={b.token} seller={b.seller} token={b.token} date={offer.ticketing === "separate_tickets" ? offer.itineraries[b.ticket]?.depart ?? null : null} />)}
        <BookLinks offer={offer} button />
      </div>
      {all && <details className="tech mt-2"><summary>All sellers found</summary><Sellers v={all} /></details>}
    </div>
  );
}

/** Which of the two flights moved the price, from what each cost as its own ticket. */
function WhyChanged({ history }: { history: PairPrice[] }) {
  const last = history[history.length - 1], sum = (h: PairPrice) => h.out! + h.back!;
  if (last?.out == null || last.back == null) return null;
  const was = [...history].reverse().find((h) => h.out != null && h.back != null && Math.round(sum(h)) !== Math.round(sum(last)));
  if (!was) return null;
  const move = (name: string, a: number, b: number) => (Math.round(a) === Math.round(b) ? `the ${name} stayed at ${money(b)}` : `the ${name} went ${b > a ? "up" : "down"} from ${money(a)} to ${money(b)}`);
  return <p className="mt-2 text-sm">Bought one by one, since {pastDay(onMyClock(was.started_at))} {move("departing flight", was.out!, last.out)} and {move("return", was.back!, last.back)}.</p>;
}

/** Pick a departing and a return flight for one choice of dates: what the two cost now, where to buy them and their price history. */
export function FlightsPanel({ pair, leave, trip, res, rank, start, watching, onWatch, onShown, onOutdated }: {
  pair: Pair; leave: string | null; trip: Trip; res: Results; rank: number | null; watching: (o: Offer) => boolean; onWatch: (o: Offer) => void; onOutdated: () => void;
  start?: string; onShown: (s: Shown | null) => void;  // the two flights to open with, and the two on the page
}) {
  const { pick, verified, older_check: older } = pair;
  const main: Offer | undefined = verified?.offer ?? pair.options[0];
  const [want, setWant] = useState<string[]>((start ?? main?.key)?.split(" || ") ?? []);  // departing, returning
  const [data, setData] = useState<Flights | null>(null), [loaded, setLoaded] = useState<string[] | null>(null), [lost, setLost] = useState(false), [tries, setTries] = useState(0);
  const run = res.run?.id;
  const outdated = useRef(onOutdated), details = useRef<HTMLDivElement>(null);
  const [side, setSide] = useState<"out" | "back">("out");  // a phone shows one direction at a time
  const [past, setPast] = useState(false);  // the picked flights are scrolled away, so the bar repeats them
  const pickedBox = useCallback((el: HTMLDivElement | null) => {
    if (!el) return;
    const seen = new IntersectionObserver(([e]) => setPast(!e.isIntersecting && e.boundingClientRect.top < 0));
    seen.observe(el);
    return () => seen.disconnect();
  }, []);
  useEffect(() => { outdated.current = onOutdated; });
  useEffect(() => {
    let live = true;
    const q = new URLSearchParams({ depart: pair.depart, ret: pair.ret, ...(leave && { leave }), ...(want[0] && { out: want[0] }), ...(want[1] && { back: want[1] }) });
    api<Flights>(`/api/trips/${encodeURIComponent(trip.name)}/flights?${q}`).then((f) => {
      if (!live) return;
      if (f.run !== run) return outdated.current();  // a newer search finished: the page has to catch up first
      setData(f);
      setLoaded(want);
      setLost(false);
    }).catch(() => { if (live) setLost(true); });
    return () => { live = false; };
    // `res` changes with each load, and prices, rules and checks only with it.
  }, [want, res, tries, run, pair.depart, pair.ret, leave, trip.name]);

  const p = data?.picked, loading = loaded !== want, both = p && `${p.out} || ${p.back}`, first = !!main && both === main.key;
  useEffect(() => { onShown(p ? { key: `${p.out} || ${p.back}`, offer: [...p.offers].sort((a, b) => nowPrice(a) - nowPrice(b))[0] ?? null, loading } : null); }, [p, loading, onShown]);
  const several = trip.origin.includes(",") || trip.destination.includes(",");
  // A side with airports in several cities is named by the airport this flight uses.
  const name = (x: Results["from"], used: string) => (x.label && x.label !== x.city ? used : x.city ?? x.code);
  const before = data?.earlier.find((e) => `${e.out} || ${e.back}` !== main?.key);
  const holiday = pair.ret_holiday ?? pair.depart_holiday;
  // The same price the ticket shows: the airline's when it is current, else the search's.
  const price = p?.offers.length ? Math.min(...p.offers.map(nowPrice)) : null;
  const there = p ? Math.round(p.stay_hours) : 0;
  const seen = p && [...p.history].reverse().find((h) => h.price != null), last = p?.history[p.history.length - 1];
  const watchable = p && ({ itineraries: p.flights, carriers: p.flights.flatMap((f) => f.carriers) } as Offer);
  return (
    <section className="flights rise" aria-label={`Flights for ${range(pair)}`}>
      <div>
        <h2>Flights for {range(pair)}</h2>
        {!data && !lost && <p className="mt-1 text-muted" role="status">Loading flights…</p>}
        {lost && <p role="alert" className="mt-1">Couldn’t load the flights. <button type="button" className="link" onClick={() => setTries(tries + 1)}>Try again</button></p>}
        {data && !p && <p className="mt-1 text-muted">{pair.status === "no_results" ? `The search listed no flights${leave ? ` from ${leave}` : ""} on these dates.` : "There are no flights to show for these dates."}</p>}
        {p && <p className="mt-1 text-sm text-muted">{timeZoneText({ itineraries: p.flights }, name(res.from, p.flights[0].origin), name(res.to, p.flights[0].destination))}</p>}
        {data && p && before && (
          <p className="mt-2">The best match on {pastDay(onMyClock(before.at))} was the {clock(before.depart.slice(0, 16))} flight out and the {clock(before.ret.slice(0, 16))} back{before.price != null && `, then ${money(before.price)}`}.{" "}
            {both === `${before.out} || ${before.back}`
              ? main && <button type="button" className="link" onClick={() => setWant(main.key.split(" || "))}>Back to today’s best match</button>
              : <button type="button" className="link" onClick={() => setWant([before.out, before.back])}>See those flights</button>}</p>
        )}
        {pair.errors.length > 0 && <p className="mt-2 text-sm">One of the searches for these dates failed, so there may be {pick ? "cheaper" : "other"} flights.</p>}
        <Technical lines={pair.errors} className="mt-2" />
      </div>
      {p && watchable && (
        <div ref={pickedBox} aria-live="polite">
          <div className="picked-row">
            <h3>{first ? rank === 1 ? "Your best match" : "Best match for these dates" : "The flights you picked"}{there > 0 && <span className="font-normal">, {plural(there, "hour")} {res.to.city ? `in ${res.to.city}` : "there"}</span>}</h3>
            {price != null ? <span className="num text-[26px]">{money(price)}</span> : <span className="text-muted">No price now</span>}
            <WatchButton what="these flights" on={watching(watchable)} onClick={() => onWatch(watchable)} />
          </div>
          {p.flights.map((it, i) => <FlightArc key={i} it={it} names={several ? res.airport_names : {}} />)}
          <OtherAirport offer={watchable} names={res.airport_names} same={pair.same_home_price} />
        </div>
      )}
      {data && p && (
        <div>
          <div className="pick-bar">
            <h3>Change flights</h3>
            <p className="text-sm">{past ? <>{p.flights.map((it) => clock(it.depart.slice(0, 16))).join(" out, ")} back{price != null ? <>, <b className="font-medium">{money(price)}</b></> : ", no price now"}.</> : "Pick another departure or return."}{" "}
              <button type="button" className="link" onClick={() => details.current?.scrollIntoView({ block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" })}>Tickets and price history</button></p>
          </div>
          <div className="pick-sides" role="group" aria-label="Which flight to change">
            <Pill on={side === "out"} onClick={() => setSide("out")}>Departing, {clock(p.flights[0].depart.slice(0, 16))}</Pill>
            <Pill on={side === "back"} onClick={() => setSide("back")}>Return, {clock(p.flights[1].depart.slice(0, 16))}</Pill>
          </div>
          <div className="picks" data-side={side}>
          <FlightList step={1} title={`Departing, ${day(pair.depart)}`} note="Round-trip price with the cheapest return for each" rows={data.out} picked={p.out} places={several} onPick={(k) => setWant([k, p.back])} />
          <div>
            <FlightList step={2} title={`Return, ${day(pair.ret)}`} note={`Round-trip price with the ${clock(p.flights[0].depart.slice(0, 16))} departure`} rows={data.back} picked={p.back} places={several} onPick={(k) => setWant([p.out, k])} />
            {!data.all_priced && <p className="mt-2 text-sm text-muted">Returns without a known price for this departure aren’t listed. The next search adds them.</p>}
          </div>
          </div>
        </div>
      )}
      {p && watchable && (
        <div ref={details} className="scroll-mt-2">
          <div className="grid gap-x-10 gap-y-6 md:grid-cols-2">
            <div>
              {p.offers.map((o) => <Ticket key={o.ticketing} offer={o} all={res.verifications.find((v) => optionKey(v.offer) === optionKey(o))} />)}
              {!p.offers.length && (
                <p>{last?.unknown ? "The latest search couldn’t check these flights, so the price now is unknown." : "The latest search has no price for these two flights together."}
                  {seen && <span className="text-muted"> The last price was {money(seen.price)} on {pastDay(onMyClock(seen.started_at))}. It isn’t current.</span>}</p>
              )}
              <p className="mt-3 text-sm text-muted">Every flight’s search price is saved each time, watched or not.{!watching(watchable) && ` ${watchText(trip)}`}</p>
              <p className="mt-2 text-sm text-muted">Check the price on the seller’s site before you book.</p>
            </div>
            <div>
              <h3 className="mb-1">Price of these two flights</h3>
              <PriceHistory flights="these flights" target={trip.target_price} runs={p.history.map((h) => ({ id: h.id, started_at: h.started_at, best_price: h.price, best_verified: h.airline, failed: h.unknown, dates_failed: 0 }))} />
              <WhyChanged history={p.history} />
            </div>
          </div>
        </div>
      )}
      {((pick && main) || older) && (
        <div>
          {pick && main && (
            <details className="tech">
              <summary>{rank ? `Why these dates are number ${rank} overall` : "How these dates are ranked"}</summary>
              <Formula pick={pick} trip={trip} />
              {(pick.rank_price !== pick.price || pick.rank_cost !== (verified ?? pair.options[0]).effective_cost) && <p className="text-sm text-muted">The order uses the best-scoring flights on these dates, at {money(pick.rank_price)}, seller not confirmed. They can be other flights than the best match.</p>}
              {holiday && <p className="text-sm text-muted">{holiday === "Day off" ? "A day you already have off" : holiday} falls on these dates, so it doesn’t cost a day off.</p>}
            </details>
          )}
          {older && (
            <details className="tech mt-1">
              <summary>An older airline price, {money(older.price)}, probably out of date</summary>
              <OfferRow offer={{ ...older.offer, check: null }} price={older.price}>
                <p className="text-sm">Confirmed {ago(older.checked_at)}{older.fares && ` (${fareText(older.fares)})`}. {older.in_search ? "The lowest fare for these flights is higher now." : "The latest search doesn’t list these flights."}</p>
              </OfferRow>
            </details>
          )}
        </div>
      )}
    </section>
  );
}

/** price + days off − time there, with the numbers the ranking really used. */
export function formulaParts(pick: NonNullable<Pair["pick"]>, trip: Trip) {
  const off = pick.rank_pto_days * trip.prefs.pto_day_cost;
  // Rounded so the numbers on screen add up.
  const [fare, total] = [Math.round(pick.rank_price), Math.round(pick.rank_cost)];
  return { fare, off, there: Math.max(0, Math.round(fare + off - total)), total };
}
/** The score that sets the order. It has no dollar sign because it isn't a price. */
export const score = (n: number) => (n < 0 ? "−" : "") + Math.abs(n).toLocaleString("en-US");

function Formula({ pick, trip }: { pick: NonNullable<Pair["pick"]>; trip: Trip }) {
  const f = formulaParts(pick, trip);
  const parts = [[money(f.fare), "fare"], [`+ ${money(f.off)}`, daysOff(pick.rank_pto_days).toLowerCase()],
    [`− ${money(f.there)}`, `${plural(Math.round(pick.rank_stay_hours ?? 0), "hour")} there`], [`= ${score(f.total)}`, "score, lowest wins"]];
  return <><div className="formula">{parts.map(([value, label]) => <Fragment key={label}><span><span className="num">{value}</span><span className="text-sm text-muted">{label}</span></span></Fragment>)}</div>
    <p className="text-sm text-muted">Every 24 hours there take off {money(trip.prefs.extra_day_value)}. The score only sets the order. It isn’t a price.</p></>;
}
