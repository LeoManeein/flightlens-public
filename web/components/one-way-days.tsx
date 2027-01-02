"use client";
import { useEffect, useRef, useState } from "react";
import { FlightArc, FlightList, nowPrice, Shown, Ticket } from "@/components/flights";
import { Button, FlipPrice, Technical } from "@/components/kit";
import { PriceHistory } from "@/components/price-history";
import { WatchButton } from "@/components/watching";
import { api, FlightRow, Offer, PairPrice, Results, SearchCost, Trip } from "@/lib/api";
import { ago, day, money, plural } from "@/lib/format";
import { moveFocus } from "@/lib/grid-keys";
import { notSearched, withCost } from "@/lib/jobs";
import { sourceText, targetText, timeZoneText, watchText } from "@/lib/trips";

type Day = Results["outbound_only"][number];
const priceOf = (r: Day) => r.options.reduce<number | null>((low, o) => (o.fit_price == null ? low : Math.min(low ?? Infinity, o.fit_price)), null);
const bestOf = (r: Day) => r.options.find((o) => o.fit_price != null && o.fit_price === priceOf(r)) ?? r.options[0];
/** The day and flight on the page. Without one, the cheapest. */
export type OneWayPick = { day: string; flight?: string };

/** A one-way trip, laid out as a round trip is: the chosen day's price, every day, then the flights of that day. */
export function OneWayDays({ trip, days, res, pick, onPick, open, onToggle, onShown, watching, onWatch, busy, cost, onRetry }: {
  trip: Trip; days: string[]; res: Results; pick: OneWayPick | null; onPick: (p: OneWayPick) => void; open: boolean; onToggle: () => void; onShown: (s: Shown | null) => void;
  watching: (o: Offer) => boolean; onWatch: (o: Offer) => void; busy: boolean; cost: SearchCost | null | undefined; onRetry: () => void;
}) {
  const box = useRef<HTMLDivElement>(null), results = res.outbound_only;
  const rows = new Map(results.map((r) => [r.depart, r])), prices = results.map(priceOf).filter((p) => p != null), least = Math.min(...prices);
  const all = [...new Set([...days, ...rows.keys()])].sort();
  const top = all.find((d) => rows.has(d) && priceOf(rows.get(d)!) === least), current = pick && all.includes(pick.day) ? pick.day : top ?? all[0], row = rows.get(current);
  const note = (r?: Day) => (!r || notSearched([r.error ?? ""]) ? "Not searched" : r.status === "source_error" ? "Couldn’t check" : priceOf(r) != null ? "" : r.options.length ? "No carry-on fare" : r.status === "no_results" ? "None listed" : "Nothing fits");
  const price = row ? priceOf(row) : null, best = row && price != null ? bestOf(row) : null, failed = row?.status === "source_error";
  const goal = price != null ? targetText(price, trip.target_price) : null, under = price != null && trip.target_price != null && Math.round(price) <= Math.round(trip.target_price);
  const text = best ? best.fit_price === best.check?.price ? `Airline price confirmed ${ago(best.check!.checked_at)}` : `Seller not confirmed. ${sourceText(best.provider, best.observed_at)}`
    : !row ? "Not searched yet" : failed ? notSearched([row.error ?? ""]) ? "Not searched, to stay within this trip’s limit of paid searches." : "Couldn’t check this day. There may be flights."
      : row.options.length ? "Flights fit, but only a pricier fare includes a carry-on. Confirming with the airline finds that price."
        : row.status === "no_results" ? "The search worked and listed no flights." : "Flights were found, but none fit your rules.";
  const rank = price == null || prices.length < 2 ? "" : current === top || price === least ? "Your cheapest day" : `${money(price - least)} more than your cheapest day`;
  return (
    <>
      <div className="readout">
        <FlipPrice value={price} failed={failed} className="price" />
        <div className="min-w-0">
          <p className="text-lg leading-snug">{day(current)}</p>
          {best && <p className="font-medium">{`${best.itineraries[0].origin} to ${best.itineraries[0].destination}`}</p>}
          <p className="text-muted">{text}</p>
          {best && best.fit_price !== nowPrice(best) && <p><b className="font-medium">Airline price {money(nowPrice(best))}</b>, confirmed {ago(best.check!.checked_at)}.</p>}
          {(rank || goal) && <p className="text-muted">{rank && <span className={price === least ? "font-medium text-hot" : ""}>{rank}{goal && ". "}</span>}{goal && <span className={under ? "font-medium text-hot" : ""}>{goal}</span>}</p>}
        </div>
        {row?.options.length ? <Button kind="go" aria-expanded={open} onClick={onToggle}>{open ? "Hide flights" : "View flights"}</Button>
          : !row || failed ? <Button kind="go" disabled={busy || cost === undefined} onClick={onRetry}>{busy ? "Searching…" : withCost(row ? "Try again" : "Search now", cost)}</Button> : <span />}
      </div>
      {row?.error && <Technical lines={[row.error]} className="mb-3" />}
      {all.length > 1 && (
        <div ref={box} className="board loose" role="group" aria-label="Days">
          {all.map((d, i) => {
            const r = rows.get(d), cost = r ? priceOf(r) : null, text = d === top && prices.length > 1 ? "Cheapest" : note(r);
            return (
              <button key={d} type="button" data-key={d} className={`cell ${d === top ? "top" : ""} ${cost == null ? "unpriced" : ""}`} style={{ "--nth": i } as React.CSSProperties}
                aria-pressed={d === current} tabIndex={d === current ? 0 : -1} aria-label={[day(d), cost != null && money(cost), text].filter(Boolean).join(", ")}
                onClick={() => onPick({ day: d })} onKeyDown={(e) => moveFocus(e, box.current)}>
                <span className="cell-dates always">{day(d)}</span>
                <span className="num">{cost != null ? money(cost) : r?.status === "source_error" ? "?" : "–"}</span>
                <span className="cell-note">{text || "\u00a0"}</span>
              </button>
            );
          })}
        </div>
      )}
      {open && row && row.options.length > 0 && <DayFlights key={current} row={row} trip={trip} res={res} flight={pick?.flight} cheapest={current === top} onPick={(flight) => onPick({ day: current, flight })} onShown={onShown} watching={watching} onWatch={onWatch} />}
    </>
  );
}

/** The flights of one day: the picked one, the others, where to buy it and what it cost in each search. */
function DayFlights({ row, trip, res, flight, cheapest, onPick, onShown, watching, onWatch }: {
  row: Day; trip: Trip; res: Results; flight?: string; cheapest: boolean; onPick: (key: string) => void; onShown: (s: Shown | null) => void; watching: (o: Offer) => boolean; onWatch: (o: Offer) => void;
}) {
  const [history, setHistory] = useState<Record<string, Omit<PairPrice, "out" | "back">[]> | null>(null), [lost, setLost] = useState(false), [tries, setTries] = useState(0);
  useEffect(() => {
    let live = true;
    api<NonNullable<typeof history>>(`/api/trips/${encodeURIComponent(trip.name)}/one-way-prices?depart=${row.depart}`)
      .then((h) => { if (live) { setHistory(h); setLost(false); } }).catch(() => { if (live) setLost(true); });
    return () => { live = false; };
    // `res` changes with each load, and a price just confirmed comes without a new search.
  }, [trip.name, row.depart, res, tries]);
  const best = bestOf(row), o = row.options.find((x) => x.key === flight) ?? best, it = o.itineraries[0], on = watching(o);
  useEffect(() => { onShown({ key: o.key, offer: o }); }, [o, onShown]);
  useEffect(() => () => onShown(null), [onShown]);  // a day without flights has none to confirm
  const several = trip.origin.includes(",") || trip.destination.includes(","), past = history?.[o.key];
  const name = (x: Results["from"], used: string) => (x.label && x.label !== x.city ? used : x.city ?? x.code);
  const list: FlightRow[] = [...row.options].sort((a, b) => a.itineraries[0].depart.localeCompare(b.itineraries[0].depart))
    .map((x) => ({ key: x.key, flight: x.itineraries[0], price: x.fit_price ?? x.price, group: x.fit_price == null ? "fare" : "fits", reasons: [], was: null, needs_fare: x.fit_price == null }));
  return (
    <section className="flights rise" aria-label={`Flights on ${day(row.depart)}`}>
      <div>
        <h2>Flights on {day(row.depart)}</h2>
        <p className="mt-1 text-sm text-muted">{timeZoneText(o, name(res.from, it.origin), name(res.to, it.destination))}</p>
      </div>
      <div aria-live="polite">
        <div className="picked-row">
          <h3>{o === best ? cheapest ? "Your best match" : "Best match for this day" : "The flight you picked"}</h3>
          <span className="num text-[26px]">{money(nowPrice(o))}</span>
          <WatchButton what="this flight" on={on} onClick={() => onWatch(o)} />
        </div>
        <FlightArc it={it} names={several ? res.airport_names : {}} />
      </div>
      {list.length > 1 && (
        <div>
          <FlightList title="Change flight" note={`${plural(list.length, "flight")} that day, in the order they leave`} rows={list} picked={o.key} places={several} onPick={onPick} />
        </div>
      )}
      <div className="grid gap-x-10 gap-y-6 md:grid-cols-2">
        <div>
          <Ticket offer={o} all={res.verifications.find((v) => v.offer.key === o.key)} />
          <p className="mt-3 text-sm text-muted">Every flight’s search price is saved each time, watched or not.{!on && ` ${watchText(trip)}`}</p>
          <p className="mt-2 text-sm text-muted">Check the price on the seller’s site before you book.</p>
        </div>
        <div>
          <h3 className="mb-1">Price of this flight</h3>
          {lost ? <p role="alert">Couldn’t load the price history. <button type="button" className="link" onClick={() => setTries(tries + 1)}>Try again</button></p>
            : !history ? <p className="text-muted" role="status">Loading…</p>
              : <PriceHistory flights="this flight" target={trip.target_price} runs={(past ?? []).map((h) => ({ id: h.id, started_at: h.started_at, best_price: h.price, best_verified: h.airline, failed: h.unknown, dates_failed: 0 }))} />}
        </div>
      </div>
    </section>
  );
}
