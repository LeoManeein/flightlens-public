// Plain words for what is known about a trip. A failed search always means "couldn't check, price unknown".
import { Itinerary, Offer, Pair, Trip, TripSummary, Watch } from "@/lib/api";
import { airlineName, sellersOf } from "@/lib/airlines";
import { isOneWay } from "@/lib/trip-fields";
import { ago, clock, day, list, money, plural, windowText } from "@/lib/format";

/** good: at or under target. over: above it. priced: no target. failed: couldn't check. none: checked, nothing fits. empty: checked, no flights listed at all. new: these dates were never searched. past: no dates left. */
export type TripState = "good" | "over" | "priced" | "failed" | "none" | "empty" | "new" | "past";
export const STATE_NAMES: Record<TripState, string> = {
  good: "At or under target", over: "Above target", priced: "Price found", failed: "Couldn’t check", none: "Nothing fits your rules", empty: "No flights listed", new: "Not searched", past: "No dates left",
};

/** The best round trip, or the lowest one-way when there are no round trips to look for. */
export const tripPrice = (t: TripSummary) => t.best?.price ?? (t.dates.total ? null : t.one_way.price);

export function tripState(t: TripSummary): TripState {
  const price = tripPrice(t);
  // The target is for the whole trip, so beside round trips a one-way price is never compared with it.
  if (price != null) return !(t.best || isOneWay(t.trip)) || t.trip.target_price == null ? "priced" : price <= t.trip.target_price ? "good" : "over";
  if (!t.dates.total && !t.one_way.total) return t.dates_left ? "new" : "past";
  return t.dates.failed || t.one_way.failed ? "failed" : t.none_listed ? "empty" : "none";
}

export function targetText(price: number, target: number | null): string | null {
  if (target == null) return null;
  const gap = Math.round(price) - Math.round(target);
  return gap === 0 ? `Right at your ${money(target)} target` : `${money(Math.abs(gap))} ${gap < 0 ? "under" : "above"} your ${money(target)} target`;
}

export function stateText(t: TripSummary): string {
  const state = tripState(t), price = tripPrice(t);
  if (price != null) return t.best || isOneWay(t.trip) ? targetText(price, t.trip.target_price) ?? (t.best ? "No target price set" : "Lowest one-way price") : "Lowest one-way price";
  if (state === "past") return "No dates left to search";
  return state === "new" ? "Not searched yet" : state === "failed" ? "Couldn’t check. Price unknown" : STATE_NAMES[state];
}

/** Best finds first: furthest under target, then closest above it, then everything without a price. */
export function byBestFind(a: TripSummary, b: TripSummary): number {
  const group = { good: 0, over: 1, priced: 2, failed: 3, none: 4, empty: 5, new: 6, past: 7 };
  const share = (t: TripSummary) => ((t.best || isOneWay(t.trip)) && t.trip.target_price ? tripPrice(t)! / t.trip.target_price : 0);
  return group[tripState(a)] - group[tripState(b)] || share(a) - share(b) || a.trip.name.localeCompare(b.trip.name);
}

/** A trip with several stops, by its cities. More than two are counted, so the name stays one line in a sentence. */
export const stopsName = (cities: string[]) => (cities.length > 2 ? `${cities[0]} and ${cities.length - 1} more stops` : list(cities));

export const stopsRule = (max: number) => (max === 0 ? "Nonstop" : `Up to ${plural(max, "stop")}`);

export function rulesText(t: Trip): string {
  const p = t.prefs;
  const window = (verb: string, w: Trip["outbound"]["depart_between"]) => w && (w.start || w.end) ? `${verb} ${windowText(w)}` : null;
  const leg = (name: string, l: Trip["outbound"]) => {
    const parts = [window("leave", l.depart_between), window("land", l.arrive_between), l.arrive_same_day ? "same day" : null].filter(Boolean);
    return parts.length ? `${name}: ${parts.join(", ")}` : null;
  };
  const first = [stopsRule(p.max_stops), p.max_duration_hours && `at most ${plural(p.max_duration_hours, "hour")} each way`, p.carry_on_required && "carry-on included",
    p.min_hours_at_destination && `at least ${plural(p.min_hours_at_destination, "hour")} there`, p.same_home_airport && "home to the airport you left from", p.only_carriers?.length && `only ${list(p.only_carriers.map(airlineName))}`, p.exclude_carriers.length && `not ${list(p.exclude_carriers.map(airlineName))}`];
  return [first.filter(Boolean).join(", "), leg("Going", t.outbound), leg("Coming back", t.return)].filter(Boolean).join(". ") + ".";
}

export const daysOff = (n: number) => (n ? plural(n, "day") + " off" : "No days off");
export const airlinesOf = (codes: string[]) => list(sellersOf(codes).map(airlineName));
export const pairKey = (p: { depart: string; ret: string }) => `${p.depart}|${p.ret}`;
export const range = (p: { depart: string; ret: string }) => (p.ret === p.depart ? day(p.depart) : `${day(p.depart)} to ${day(p.ret)}`);

/** "LGA to DEN and back", or where it differs on the way home. */
export function routeText([out, back]: [string, string][]): string {
  if (!back) return `${out[0]} to ${out[1]}`;
  if (back[0] === out[1]) return back[1] === out[0] ? `${out[0]} to ${out[1]} and back` : `${out[0]} to ${out[1]}, back to ${back[1]}`;
  return `${out[0]} to ${out[1]}, then ${back[0]} to ${back[1]}`;
}

export type PairState = "priced" | "failed" | "fare" | "none" | "new";
export function pairState(p: Pair): PairState {
  if (p.pick) return "priced";
  if (p.status === "new") return "new";
  if (p.status === "source_error" || p.errors.length) return "failed";
  return p.needs_fare.length ? "fare" : "none";
}
export const PAIR_TEXT: Record<Exclude<PairState, "priced">, string> = {
  failed: "Couldn’t check", fare: "No carry-on fare", none: "Nothing fits", new: "Not searched",
};

/** Where a price came from and how old it is. Backup answers can be up to 3 hours older than the search. */
export function sourceText(provider: string, at: string): string {
  const paid = provider.includes("serpapi"), free = provider.includes("fli");
  if (provider === "seller_check") return `Found by a check with the airline, ${ago(at)}`;
  return `Found by ${paid && free ? "the free search and a paid backup search" : paid ? "a paid search" : "the free search"}, ${ago(at)}`;
}

/** Checks saved earlier can name the airline twice: "Delta Delta Main Basic". */
export const fareText = (fares: string) => fares.split(" + ").map((f) => f.replace(/^(.+?) (?=\1( |$))/, "")).join(" + ");

/** What watching does for this trip, by the rules automatic searches follow (recheck.py), and that it can cost paid checks. */
export function watchText({ monitor: m }: Trip): string {
  if (m.verify_top < 1 || m.max_calls_per_run < 2) return "This trip is set to confirm no prices, so watched flights aren’t confirmed. You can change that in Edit trip.";
  if (!m.enabled) return "Automatic searches are off for this trip, so watched flights are confirmed only when you ask. They go first.";
  return `Automatic searches confirm watched flights first, using paid checks. ${m.weekday && m.recheck_after_days < 7 ? "They confirm them again each week." : `They confirm them again after ${plural(m.recheck_after_days, "day")}, or sooner if the search price moves by ${money(m.recheck_price_move)}.`} ${
    m.alerts ? `You get an alert when the airline’s price drops by ${money(m.alert_min_drop)} or more.` : "Alerts are off for this trip."}`;
}

/** The same for a whole plan of a trip with several stops, which takes `checks` to confirm. */
export function watchPlanText({ monitor: m }: Trip, checks: number): string {
  if (m.verify_top < 1 || m.max_calls_per_run < 2) return "This trip is set to confirm no prices, so this plan isn’t confirmed and sends no alerts. You can change that in Edit trip.";
  const when = !m.enabled ? "Automatic searches are off for this trip, so its price is checked only when you ask. You can turn them on in Edit trip."
    : `Automatic searches confirm it first, using paid checks.${checks > m.max_calls_per_run ? ` It takes ${checks} and a run may use ${m.max_calls_per_run}, so confirming all of it can take several runs.` : ""}`;
  return `${when} ${m.alerts ? `You get an alert when its confirmed total drops by ${money(m.alert_min_drop)} or more.` : "Alerts are off for this trip."}`;
}

/** How many days after leaving it lands, by the local dates. Crossing the date line can make it land the day before. */
export function landing(it: Itinerary): string {
  const days = Math.round((Date.parse(it.arrive.slice(0, 10)) - Date.parse(it.depart.slice(0, 10))) / 864e5);
  return !days ? "" : days === 1 ? "next day" : days === -1 ? "the day before" : `${plural(Math.abs(days), "day")} ${days > 0 ? "later" : "earlier"}`;
}

export const stopsText = (it: Itinerary) => (it.stops ? `${plural(it.stops, "stop")}${it.via.length ? ` in ${it.via.join(", ")}` : ""}` : "Nonstop");

/** How far the destination's clock is from the origin's, from the flight's own local times and length. */
export function clockShift(it: Itinerary): number | null {
  const shift = (Date.parse(it.arrive.slice(0, 16) + "Z") - Date.parse(it.depart.slice(0, 16) + "Z")) / 60000 - it.duration_min;
  return shift % 15 === 0 && Math.abs(shift) <= 1560 ? shift : null; // anything else means the times don't add up, so say nothing
}

export function timeZoneText(offer: Pick<Offer, "itineraries">, home: string, away: string): string {
  const [out, back] = offer.itineraries;
  const there = clockShift(out), later = back ? clockShift(back) : null;
  if (there == null) return "Times are local.";
  const hours = (m: number) => (m % 60 ? `${Math.floor(m / 60)} h ${m % 60} min` : plural(m / 60, "hour"));
  const text = (m: number, than = home) => (m ? `${hours(Math.abs(m))} ${m > 0 ? "ahead of" : "behind"} ${than}` : `on the same time as ${than}`);
  const ret = later == null ? there : 0 - later;
  // Other airports on the way home can be in another time zone, so each way is described by its own.
  if (back && later == null) return `Times are local. ${away} is ${text(there)} when you arrive.`;
  if (back && ret !== there && (back.origin !== out.destination || back.destination !== out.origin))
    return `Times are local. ${out.destination} is ${text(there, out.origin)} when you arrive. ${back.origin} is ${text(ret, back.destination)} when you fly home.`;
  return ret === there ? `Times are local. ${away} is ${text(there)}.`
    : `Times are local. ${away} is ${text(there)} when you arrive and ${ret ? `${hours(Math.abs(ret))} ${ret > 0 ? "ahead" : "behind"}` : "on the same time"} when you fly home, because the clocks change.`;
}

/** The API's rule reasons in plain words. Anything unrecognized is shown as it is. */
export function plainReason(reason: string): string {
  const swap: [RegExp, (...m: string[]) => string][] = [
    [/^(\w+)→(\w+) (departs|arrives) (\d\d:\d\d), outside (\S+)–(\S+)$/, (_, a, b, verb, at, from, to) => {
      const limit = from === "any" ? `before ${clock(to)}` : to === "any" ? `after ${clock(from)}` : `${clock(from)} to ${clock(to)}`;
      return `${a} to ${b} ${verb === "departs" ? "leaves" : "lands"} at ${clock(at)}, you want ${limit}`;
    }],
    [/^(\w+)→(\w+) arrives next day.*$/, (_, a, b) => `${a} to ${b} lands the next day`],
    [/^(\w+)→(\w+) has (\d+) stops? \(max (\d+)\)$/, (_, a, b, n, max) => `${a} to ${b} has ${plural(+n, "stop")}, you allow ${max === "0" ? "none" : max}`],
    [/^(\w+)→(\w+) takes ([\d.]+)h \(max ([\d.]+)h\)$/, (_, a, b, n, max) => `${a} to ${b} takes ${n} hours, you allow ${max}`],
    [/^only (\d+)h in (\w+) \(min ([\d.]+)h\)$/, (_, n, where, min) => `Only ${plural(+n, "hour")} in ${where}, you want ${min}`],
    [/^lowest fare on (.+) excludes a full carry-on.*$/, (_, codes) => `The lowest fare on ${list(codes.split(", ").map(airlineName))} has no carry-on`],
    [/^leaves from (\w+) but lands back at (\w+)$/, (_, a, b) => `Leaves from ${a} and lands back at ${b}, you want the same airport`],
    [/^lands at (\w+) but flies home from (\w+), another city$/, (_, a, b) => `Lands at ${a} and flies home from ${b}, you want the same city`],
    [/^flies home from (\w+) before landing (there|in \w+)$/, (_, a, where) => `Flies home from ${a} before landing ${where}`],
    [/^excluded carrier (\w+)$/, (_, c) => `You never fly ${airlineName(c)}`],
    [/^(\w+) isn't one of your airlines \((.+)\)$/, (_, c, mine) => `On ${airlineName(c)}, you only fly ${list(mine.split(", ").map(airlineName))}`],
  ];
  for (const [pattern, say] of swap) if (pattern.test(reason)) return reason.replace(pattern, say as (...m: string[]) => string);
  return reason.replace(/→/g, " to ");
}

export const watches = (w: Watch, o: Offer) => {
  const [out, back] = o.itineraries;
  return w.out_date === out.depart.slice(0, 10) && w.out_flights.join() === out.flights.join()
    && (w.ret_date ?? null) === (back ? back.depart.slice(0, 10) : null) && w.ret_flights.join() === (back?.flights ?? []).join();
};
