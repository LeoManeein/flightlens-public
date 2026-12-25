"use client";
import { Fragment, useEffect, useState } from "react";
import { Airlines, Button, Tails, Technical } from "@/components/kit";
import { api, Itinerary, Offer, OfferCheck, Pair, Results, Trip, Verification } from "@/lib/api";
import { ago, clock, day, longDur, money, monthDay, nights, plural } from "@/lib/format";
import { airlinesOf, daysOff, fareText, landing, pairKey, plainReason, range, sourceText, stopsText, timeZoneText, watchText } from "@/lib/trips";

const optionKey = (o: Offer) => o.key + o.ticketing;
export const ticketText = (o: Offer) => (o.itineraries.length < 2 ? "One-way ticket" : o.ticketing === "single_ticket" ? "One ticket" : "Two separate tickets");
const BAG: Record<string, string> = { included: "Carry-on included", excluded: "No carry-on at this price", unknown: "Carry-on not confirmed" };
export const bagText = (value?: string) => BAG[value ?? "unknown"] ?? BAG.unknown;
/** A search doesn't say what a fare includes. This is what the airline's lowest fare usually comes with. */
const usualBag = (value?: string) => ({ included: "Carry-on usually included, not confirmed", excluded: "Usually no carry-on at this price" })[value ?? ""] ?? BAG.unknown;

/** Google Flights' page for these exact flights: every seller, airline and agencies. */
export function BookLinks({ offer, button = false }: { offer: Offer; button?: boolean }) {
  if (!offer.links?.length) return null;
  return (
    <span className="inline-flex flex-wrap gap-x-3 gap-y-2">
      {offer.links.map((l, i) => {
        const it = offer.itineraries[i];
        return (
          <a key={l.url} href={l.url} target="_blank" rel="noopener noreferrer" title={`Open ${l.label} on Google Flights`} className={button ? "btn" : "link text-sm"}>
            {offer.links.length > 1 && it ? <>{button && <Tails codes={it.carriers} />}{airlinesOf(it.carriers)}, {monthDay(it.depart)}</> : "See sellers"}
            <span aria-hidden> ↗</span><span className="sr-only"> on Google Flights, opens a new tab</span>
          </a>
        );
      })}
    </span>
  );
}

const Time = ({ iso, note }: { iso: string; note?: string }) => {
  const [time, half] = clock(iso.slice(0, 16)).split(" ");
  return <p className="num">{time.includes(":") ? time : `${time}:00`}<small> {half}</small>{note ? <small> {note}</small> : null}</p>;
};

/** One direction: local times at each end, the length of the trip on the arc, stops below it. */
function Leg({ it, names }: { it: Itinerary; names: Record<string, string> }) {
  const airport = (code: string) => <p className="text-sm text-muted"><span className="text-ink">{code}</span> {names[code] ?? ""}</p>;
  return (
    <div className="leg">
      <div>
        <p className="font-medium">{day(it.depart)}</p>
        <p className="text-sm text-muted"><Airlines codes={it.carriers} /><br /><span>{it.flights.join(", ")}</span></p>
      </div>
      <div><Time iso={it.depart} />{airport(it.origin)}</div>
      <div className="path">
        <svg aria-hidden viewBox="0 0 100 34" preserveAspectRatio="none">
          <path d="M0 30Q50 -6 100 30" fill="none" stroke="var(--ink)" strokeWidth="1.8" vectorEffect="non-scaling-stroke" />
        </svg>
        <span className="length">{longDur(it.duration_min)}</span>
        <span className="stops">{it.stops ? `${plural(it.stops, "stop")}${it.via.length ? `, ${it.via.join(", ")}` : ""}` : "Nonstop"}</span>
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

function checkText(c: OfferCheck): string {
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
            {day(it.depart)}, {it.origin} to {it.destination}, {clock(it.depart.slice(0, 16))} to {clock(it.arrive.slice(0, 16))}{landing(it) && `, ${landing(it)}`}. {stopsText(it)}, {longDur(it.duration_min)}. {it.flights.join(", ")}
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

/** `of`: how many there are, when only the best few are listed. */
function OfferGroup({ title, note, offers, of = offers.length, onAll }: { title: string; note?: string; offers: Offer[]; of?: number; onAll: () => void }) {
  if (!offers.length) return null;
  return (
    <div className="mt-4 first:mt-0">
      <h3>{title}</h3>
      {note && <p className="text-sm text-muted">{note}</p>}
      {offers.map((o) => <OfferRow key={optionKey(o)} offer={o} />)}
      {of > offers.length && <p className="mt-2 text-sm text-muted">Showing {offers.length} of {of}. <button type="button" className="link" onClick={onAll}>Show all</button></p>}
    </div>
  );
}

/** Everything about one choice of dates: the best flights, who sells them, why they rank here, and the other options. */
export function FlightsPanel({ pair, leave, trip, res, rank, watching, onWatch, onClose, onOutdated }: {
  pair: Pair; leave: string | null; trip: Trip; res: Results; rank: number | null; watching: (o: Offer) => boolean; onWatch: (o: Offer) => void; onClose: () => void; onOutdated: () => void;
}) {
  const { pick, verified, older_check: older } = pair;
  // Counts the clicks on "Show all", so a click after a failure tries again. The full list is loaded again whenever `res` is.
  const [asked, setAsked] = useState(0), [every, setEvery] = useState<Pair | null>(null), [lost, setLost] = useState(false);
  const listed = every ?? pair, dates = pairKey(pair), showAll = () => { setLost(false); setAsked((n) => n + 1); };
  useEffect(() => {
    if (!asked) return;
    let live = true;
    api<Results>(`/api/trips/${encodeURIComponent(trip.name)}/results?full=${encodeURIComponent(dates)}${leave ? `&leave=${leave}` : ""}`).then((r) => {
      if (!live) return;
      if (r.run?.id !== res.run?.id) return onOutdated();  // a newer search finished: the page has to catch up first
      setEvery(r.pairs.find((p) => pairKey(p) === dates) ?? null);
      setLost(false);
    }).catch(() => { if (live) { setEvery(null); setLost(true); } });
    return () => { live = false; };
    // `res` changes with each load, and the rest only with it.
  }, [asked, res]);
  const main: Offer | undefined = verified ? { ...verified.offer, price: verified.price, carry_on: verified.carry_on } : pair.options[0];
  const check = verified && res.verifications.find((v) => optionKey(v.offer) === optionKey(verified.offer));
  const notMain = (o: Offer) => !main || optionKey(o) !== optionKey(main);
  const others = listed.options.filter(notMain), pricier = listed.needs_fare.filter(notMain);
  // The airline can confirm flights whose lowest fare has no carry-on, so the main flight isn't always one that fit in the search.
  const mainPricier = !!verified && trip.prefs.carry_on_required && verified.search_carry_on === "excluded";
  const fit = pair.n_passing - (main && !mainPricier ? 1 : 0), needFare = pair.n_needs_fare - (mainPricier ? 1 : 0);
  const two = main?.ticketing === "separate_tickets";
  // A side with airports in several cities is named by the airport this flight uses.
  const name = (p: Results["from"], used: string) => (p.label && p.label !== p.city ? used : p.city ?? p.code);
  const counts = [fit > 0 && `${fit} ${main ? "more fit" : "fit"} your rules`,
    needFare > 0 && `${needFare} need a pricier fare for a carry-on`, pair.n_rejected > 0 && `${pair.n_rejected} break a rule`].filter(Boolean).join(", ");
  const holiday = pair.ret_holiday ?? pair.depart_holiday;
  return (
    <section className="flights rise" aria-label={`Flights for ${range(pair)}`}>
      <div>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2>Flights for {range(pair)}</h2>
          <button type="button" className="link text-sm" onClick={onClose}>Hide flights</button>
        </div>
        {main ? (
          <>
            <p className="mt-1 mb-1.5 text-sm text-muted">{timeZoneText(main, name(res.from, main.itineraries[0].origin), name(res.to, main.itineraries[0].destination))}</p>
            {main.itineraries.map((it, i) => <Leg key={i} it={it} names={trip.origin.includes(",") || trip.destination.includes(",") ? res.airport_names : {}} />)}
            <OtherAirport offer={main} names={res.airport_names} same={pair.same_home_price} />
          </>
        ) : <p className="mt-1 text-muted">{pair.n_needs_fare ? "Every flight that fits your other rules needs a pricier fare for a carry-on." : pair.status === "no_results" ? `The search listed no flights${leave ? ` from ${leave}` : ""} on these dates.` : "None of the flights found on these dates meet every rule."}</p>}
        {pair.errors.length > 0 && <p className="mt-2 text-sm">One of the searches for these dates failed, so there may be {pick ? "cheaper" : "other"} flights.</p>}
        <Technical lines={pair.errors} className="mt-2" />
      </div>
      {main && pick && (
        <div className="grid gap-x-6 gap-y-5 md:grid-cols-2">
          <div>
            <h3>
              <Tails codes={main.carriers} />
              {verified ? `${airlinesOf(main.carriers)} ${new Set(main.carriers).size > 1 ? "sell" : "sells"} this for ${money(verified.price)}` : `${money(main.price)}, seller not confirmed`}
            </h3>
            <p className="mt-1 text-sm text-muted">
              {verified ? `Confirmed with the airline ${ago(verified.checked_at)}${verified.fares ? `: ${fareText(verified.fares)}` : ""}. ${bagText(verified.carry_on)}.`
                : `${sourceText(main.provider, main.observed_at)}. Nobody has confirmed who sells it or whether a carry-on is included.`}
              {two ? " Two separate tickets, so a delay on one doesn’t protect the other." : " One ticket."}
            </p>
            {verified && verified.search_price !== verified.price && (
              <p className="mt-1 text-sm text-muted">{verified.search_carry_on === "excluded" ? `The lowest fare is ${money(verified.search_price)}, usually without a carry-on.` : `The search showed ${money(verified.search_price)}.`}</p>
            )}
            {!verified && main.check && <p className="mt-1 text-sm">{checkText(main.check)}.</p>}
            <div className="mt-3 flex flex-wrap gap-2">
              <BookLinks offer={main} button />
              <Button aria-pressed={watching(main)} onClick={() => onWatch(main)}>{watching(main) ? "Stop watching" : "Watch these flights"}</Button>
            </div>
            <p className="mt-2 text-sm text-muted">{watchText(trip)}</p>
            <p className="mt-2 text-sm text-muted">Links open Google Flights. Check the price there before you book.</p>
            {check && <details className="tech mt-3"><summary>All sellers found</summary><Sellers v={check} /></details>}
          </div>
          <div>
            <h3>{rank ? `Why it’s number ${rank} overall` : "How it’s ranked"}</h3>
            <Formula pick={pick} trip={trip} />
            {(pick.rank_price !== pick.price || pick.rank_cost !== (verified ?? pair.options[0]).effective_cost) && <p className="text-sm text-muted">The order uses the best-scoring flights on these dates, at {money(pick.rank_price)}, seller not confirmed. They can be other flights than the ones shown.</p>}
            {holiday && <p className="text-sm text-muted">{holiday === "Day off" ? "A day you already have off" : holiday} falls on these dates, so it doesn’t cost a day off.</p>}
          </div>
        </div>
      )}
      {(others.length > 0 || pricier.length > 0 || pair.rejected.length > 0 || older) && (
        <div>
          <details className="tech" open={!main || undefined}>
            <summary>Other flights on these dates{counts && `: ${counts}`}</summary>
            <div className="pt-3">
              {older && (
                <div className="mb-4">
                  <h3>An older airline price, probably out of date</h3>
                  <OfferRow offer={{ ...older.offer, check: null }} price={older.price}>
                    <p className="text-sm">Confirmed {ago(older.checked_at)}{older.fares && ` (${fareText(older.fares)})`}. {older.in_search ? "The lowest fare for these flights is higher now." : "The latest search doesn’t list these flights."}</p>
                  </OfferRow>
                </div>
              )}
              <OfferGroup title="Fit your rules" offers={others} of={fit} onAll={showAll} />
              <OfferGroup title="Need a pricier fare for a carry-on" offers={pricier} of={needFare} onAll={showAll}
                note="The price is the lowest fare, which usually has no full-size carry-on. Confirming with the airline finds the price with one." />
              <OfferGroup title="Cheapest that break a rule" offers={listed.rejected} of={pair.n_rejected} onAll={showAll} />
              {lost && <p role="alert" className="mt-2 text-sm">Couldn’t load the other flights. Try again.</p>}
            </div>
          </details>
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
