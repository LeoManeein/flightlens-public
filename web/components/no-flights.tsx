"use client";
import Link from "next/link";
import { Button, Technical } from "@/components/kit";
import { Pair, SearchCost, Trip } from "@/lib/api";
import { codesOf } from "@/lib/airports";
import { ago, clock, day, money, monthDay, plural } from "@/lib/format";
import { withCost } from "@/lib/jobs";
import { fixText, ruleText, unmetText } from "@/lib/rules";
import { getField } from "@/lib/trip-fields";
import { airlinesOf, range, sourceText } from "@/lib/trips";

/** Google Flights' own search for these dates, or its start page when a side has several airports. */
function googleFlights(trip: Trip, pair: Pair): string {
  const [from, to] = [codesOf(trip.origin), codesOf(trip.destination)], base = "https://www.google.com/travel/flights";
  return from.length > 1 || to.length > 1 ? base : `${base}?q=${encodeURIComponent(`Flights from ${from[0]} to ${to[0]} on ${pair.depart} through ${pair.ret}`)}`;
}

/** Why these dates have no price, and what to do about it. The three cases never sound alike: flights found that break a rule,
 *  a search that worked and listed nothing, and a search that got no answer. */
export function NoFlights({ ref, kind, trip, pair, city, leave, one, cost, busy, away, open, onToggle, onFix, onStops, onRetry }: {
  ref: React.Ref<HTMLDivElement>; kind: "rules" | "empty" | "unknown"; trip: Trip; pair: Pair; city: string; leave: string | null; one: boolean;
  cost: SearchCost | null | undefined; busy: boolean; open: boolean;
  away: boolean;  // the home computer that runs free searches isn't connected
  onToggle: () => void; onFix: (field: string, value: unknown) => void; onStops: (max: number) => void; onRetry: () => void;
}) {
  const edit = (field: string, words: string) => <Link href={`/edit?name=${encodeURIComponent(trip.name)}&at=${field}`} className="btn">{words}</Link>;
  const older = pair.older_check, stops = trip.prefs.max_stops, why = pair.ruled_out;
  const off = busy || away || cost === undefined;
  const frame = (title: string, text: React.ReactNode, body: React.ReactNode) => (
    <section className="no-flights" ref={ref} aria-label={`No price for ${range(pair)}`}>
      {!one && <p className="mb-1 text-muted">{range(pair)}</p>}
      <h2 className="no-flights-title">{title}</h2>
      <p className="mt-2 max-w-[62ch] text-muted">{text}</p>
      {body}
      {older && <p className="mt-3 text-sm text-muted">Last airline price {money(older.price)}, {ago(older.checked_at)}. Not current.</p>}
    </section>
  );

  if (kind === "rules" && why && !why.rules.length) return frame("Flights found, but none make a round trip.",
    `In every option we saved, the flight home leaves before the flight there lands in ${city}. Changing a rule won’t help, but other dates might.`,
    <div className="mt-5 flex flex-wrap gap-2">
      {edit("date_mode", "Change dates")}
      <Button aria-expanded={open} onClick={onToggle}>{open ? "Hide flights" : "View flights"}</Button>
    </div>);
  if (kind === "rules" && why) {
    const { fix, total } = why, broken = fix && why.rules.find((r) => r.field === fix.field);
    const all = broken?.n === total, now = fix && getField({ ...trip, date_mode: "patterns" }, fix.field);
    const [out, back] = fix?.offer.itineraries ?? [];
    return frame(
      `${plural(total, "flight option")} found, but ${fix && all ? unmetText(fix.field, now, city) : "none fit all your rules"}.`,
      fix ? "This is the lowest-priced option that fits your other rules:" : "Each option we saved breaks at least two rules, so changing one isn’t enough.",
      <>
        {fix && (
          <div className="mt-4">
            <p className="text-[17px] font-medium">{money(fix.offer.price)} on {airlinesOf(fix.offer.carriers)}, {plural(Math.round(fix.stay_hours), "hour")} in {city}</p>
            <div className="stay-line" aria-hidden />
            <div className="flex justify-between gap-3 text-sm text-muted">
              <span>Lands {day(out.arrive)}, {clock(out.arrive.slice(0, 16))}</span>
              <span className="text-right">Flies home {day(back.depart)}, {clock(back.depart.slice(0, 16))}</span>
            </div>
            <p className="mt-2 text-sm text-muted">{sourceText(fix.offer.provider, fix.offer.observed_at)}. Seller not confirmed.{fix.needs_fare && " This fare has no carry-on, so you’d need a pricier one."}</p>
          </div>
        )}
        <div className="mt-5 flex flex-wrap gap-2">
          {fix && <Button kind="go" onClick={() => onFix(fix.field, fix.value)}>{fixText(fix.field, fix.value, now)}</Button>}
          {!fix && edit(why.rules[0]?.field ?? "prefs.max_stops", "Change the rules")}
          {edit("date_mode", fix?.field === "prefs.min_hours_at_destination" ? "Try longer dates" : "Change dates")}
          <Button aria-expanded={open} onClick={onToggle}>{open ? "Hide flights" : "View flights"}</Button>
        </div>
        {fix && <p className="mt-2.5 text-sm text-muted">Changing this rule is instant and uses no searches. It changes the rule for the whole trip. New dates need a new search.</p>}
        <h3 className="mt-6">What ruled flights out</h3>
        <p className="mb-1.5 text-sm text-muted">A search saves the lowest-priced options and some that nearly fit, not every flight.</p>
        <ul className="ruled">
          {why.rules.map((r) => <li key={r.field}><span>{ruleText(r.field, getField({ ...trip, date_mode: "patterns" }, r.field))}</span><span className="font-medium">{r.n} of {total}</span></li>)}
        </ul>
      </>);
  }
  if (kind === "empty") return frame("No flights listed for these dates.",
    `The search worked, but found nothing from ${leave ?? codesOf(trip.origin).join(", ")} to ${city} ${stops ? `with up to ${plural(stops, "stop")}` : "without a stop"}. There may be none on these days, or they may need another stop or airport.`,
    <>
      <div className="mt-5 flex flex-wrap gap-2">
        {stops < 2 && <Button kind="go" disabled={off} onClick={() => onStops(stops + 1)}>{busy ? "Searching…" : withCost(`Allow ${plural(stops + 1, "stop")} and search`, cost)}</Button>}
        {edit("origin", "Add nearby airports")}
        {edit("date_mode", "Change dates")}
      </div>
      <p className="mt-2.5 text-sm text-muted">New airports or dates need a new search too.</p>
    </>);
  const empty = pair.errors.every((e) => e.includes("no flights returned"));
  return frame("We couldn’t check these dates.",
    empty ? "The search came back empty, twice. Either no flights run on these days or the search itself failed, and we can’t tell which." : "The search got no answer, so the price is unknown. There may be flights.",
    <>
      <div className="mt-5 flex flex-wrap gap-2">
        <Button kind="go" disabled={off} onClick={onRetry}>{busy ? "Searching…" : withCost("Try again", cost)}</Button>
        <a className="btn" href={googleFlights(trip, pair)} target="_blank" rel="noopener noreferrer">Check on Google Flights<span aria-hidden> ↗</span><span className="sr-only">, opens a new tab</span></a>
      </div>
      <p className="mt-2.5 text-sm text-muted">If Google Flights lists flights for {monthDay(pair.depart)} to {monthDay(pair.ret)}, try again. If it doesn’t, try other dates or airports.</p>
      <Technical lines={pair.errors} className="mt-2" />
    </>);
}
