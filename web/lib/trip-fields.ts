import { either } from "@/lib/airports";
import { airlineName } from "@/lib/airlines";
import { FlexDates, LegPrefs, Tour, TourPlace, Trip, Window } from "@/lib/api";
import { exactMoney, list, plural, windowText } from "@/lib/format";
import { everyText, timeName } from "@/lib/search-times";

export type DateMode = "patterns" | "pairs";
export type FormState = Trip & { date_mode: DateMode };
export const ANY_TIME: LegPrefs = { depart_between: null, arrive_between: null, arrive_same_day: false };
export const FLEX: FlexDates = { one_way: false, nights: null, months: [], leave_on: [], home_on: [], skip_weeks: [], around: null, all: false, estimate: false };
export const flexOf = (t: Trip): FlexDates => t.dates.flex ?? FLEX;
/** The flights of a trip with several stops that have their own time limits. */
export const TOUR_FLIGHTS = [["there", "Flight from home"], ["between", "Flights between stops"], ["home", "Flight home"]] as const;
/** Saved without the limits and days that aren't set. The form has them all, like those of one stay. */
export const withTimes = (tour: Tour): Tour => ({ ...tour, leave_until: tour.leave_until ?? null, back_until: tour.back_until ?? null, ...Object.fromEntries(TOUR_FLIGHTS.map(([part]) => [part, { ...ANY_TIME, ...tour[part] }])) });
/** One field the assistant filled in. */
export type Change = { field: string; from: unknown; to: unknown };

const LABELS: Record<string, string> = {
  name: "Trip name", origin: "From", destination: "To", target_price: "Target price", date_mode: "Flexible or known dates",
  outbound_dates: "One-way dates going", inbound_dates: "One-way dates coming back",
  tour: "Several stops", "tour.places": "Stops", "tour.leave": "Leave", "tour.back": "Fly home", "tour.leave_until": "Leave by", "tour.back_until": "Fly home by", "tour.flex_days": "Days can move", "tour.any_order": "Stops in any order",
  "tour.home_by": "Getting home",
  ...Object.fromEntries(TOUR_FLIGHTS.flatMap(([part, name]) => { const s = part === "between" ? "" : "s"; return [
    [`tour.${part}.depart_between`, `${name} leave${s}`], [`tour.${part}.arrive_between`, `${name} land${s}`], [`tour.${part}.arrive_same_day`, `${name} land${s} the same day`]]; })),
  "dates.flex.one_way": "One way", "dates.flex.nights": "How long", "dates.flex.months": "Months", "dates.flex.leave_on": "Leave on", "dates.flex.home_on": "Come home on", "dates.flex.skip_weeks": "Weekends left out", "dates.flex.around": "Around a holiday",
  "dates.start": "Leave no earlier than", "dates.end": "Leave no later than", "dates.patterns": "Days away", "dates.pairs": "Exact dates",
  "dates.exclude_dates": "Dates to skip", "dates.extend_through_holidays": "Stay through long weekends",
  "outbound.depart_between": "Flight there leaves", "outbound.arrive_between": "Flight there lands", "outbound.arrive_same_day": "Flight there lands the same day",
  "return.depart_between": "Flight home leaves", "return.arrive_between": "Flight home lands", "return.arrive_same_day": "Flight home lands the same day",
  "prefs.max_stops": "Stops", "prefs.max_duration_hours": "Longest travel time", "prefs.min_hours_at_destination": "Time there, at least",
  "prefs.same_home_airport": "Fly home to the same airport", "prefs.other_city_home": "Fly home from another city",
  "prefs.only_carriers": "Only fly", "prefs.exclude_carriers": "Never fly", "prefs.carry_on_required": "Carry-on required", "prefs.pto_day_cost": "A day off work costs me",
  "prefs.extra_day_value": "An extra day there is worth", "monitor.enabled": "Search automatically", "monitor.weekday": "How often", "monitor.times": "When to search", "monitor.verify_top": "Options to check with the airline",
  "monitor.max_calls_per_run": "Most paid searches per run", "monitor.recheck_after_days": "Check again after days", "monitor.recheck_price_move": "Check again when the price moves by",
  "monitor.alerts": "Price alerts", "monitor.alert_min_drop": "Alert again after a drop of",
};
export const label = (field: string) => LABELS[field] ?? field;

export type Tree = Record<string, unknown>;
export const getField = (form: FormState, path: string) => path.split(".").reduce<unknown>((o, k) => (o as Tree)?.[k], form);
export const put = (tree: Tree, [key, ...rest]: string[], value: unknown): Tree =>
  ({ ...tree, [key]: rest.length ? put(tree[key] as Tree, rest, value) : value });
export const putField = (form: FormState, path: string, value: unknown) =>
  put(form as unknown as Tree, path.split("."), value) as unknown as FormState;
export const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);
/** The assistant's value is still in the form (not undone or edited since). */
export const inForm = (form: FormState, c: Change) => same(getField(form, c.field), c.to);

const cap = (s: string) => s[0].toUpperCase() + s.slice(1);
const date = (d: string) => (/^\d{4}-\d\d-\d\d$/.test(d)
  ? new Date(`${d}T12:00:00`).toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric", year: "numeric" }) : d || "…");

const DOLLARS = ["target_price", "prefs.pto_day_cost", "prefs.extra_day_value", "monitor.recheck_price_move", "monitor.alert_min_drop"];
const NO_LIMIT = ["prefs.max_duration_hours", "prefs.min_hours_at_destination"];

export const monthName = (m: string) => new Date(`${m}-01T12:00:00`).toLocaleDateString("en-US", { month: "long", ...(m.slice(0, 4) === String(new Date().getFullYear()) ? {} : { year: "numeric" }) });
export const nightsText = (n: [number, number] | null) => (!n ? "weekends" : n[0] === n[1] ? plural(n[0], "night") : `${n[0]} to ${n[1]} nights`);

const stopsText = (places: TourPlace[]) => places.map((p) => `${list(p.place.split(",").filter(Boolean)) || "?"} ${plural(p.nights, "night")}${p.by === "own" ? ", on your own" : p.day ? `, flying there ${date(p.day)}${p.day_until ? ` to ${date(p.day_until)}` : ""}` : ""}`).join(places.some((p) => p.by === "own" || p.day) ? "; " : ", ");

/** A field's value in everyday words, for "was → now". */
export function show(field: string, value: unknown): string {
  if (field.endsWith("_between")) return windowText(value as Window);
  if (field === "tour" && !value) return "one stay";
  if (field === "tour.leave_until" || field === "tour.back_until") return value ? date(value as string) : "one exact day";
  if (field === "monitor.weekday") return everyText(value as string | null);
  if (field === "dates.flex.nights") return nightsText(value as [number, number] | null);
  if ((field === "dates.flex.leave_on" || field === "dates.flex.home_on") && !(value as string[])?.length) return "any day";
  if (field === "dates.flex.skip_weeks") return (value as string[])?.length ? `week of ${list((value as string[]).map(date))}` : "none";
  if (field === "prefs.only_carriers" && !(value as string[] | undefined)?.length) return "any airline";
  if (value == null || value === "" || (Array.isArray(value) && !value.length)) return NO_LIMIT.includes(field) ? "no limit" : "blank";
  if (field === "tour") {
    const t = value as Tour;
    const times = TOUR_FLIGHTS.flatMap(([part, name]) => {
      const l = t[part] ?? ANY_TIME, s = part === "between" ? "" : "s";
      const said = [l.depart_between && `leave${s} ${windowText(l.depart_between)}`, l.arrive_between && `land${s} ${windowText(l.arrive_between)}`, l.arrive_same_day && `land${s} the same day`].filter(Boolean);
      return said.length ? [`${name} ${said.join(" and ")}`] : [];
    });
    return [stopsText(t.places) + (t.home_by === "own" ? "; home on your own" : ""), t.leave && t.back && `${date(t.leave)}${t.leave_until ? ` (or up to ${date(t.leave_until)})` : ""} to ${date(t.back)}${t.back_until ? ` (or up to ${date(t.back_until)})` : ""}`, ...times].filter(Boolean).join(". ");
  }
  if (field === "tour.places") return stopsText(value as TourPlace[]);
  if (field === "tour.leave" || field === "tour.back") return date(value as string);
  if (field === "tour.flex_days") return value ? `${plural(value as number, "day")} either side` : "exactly these";
  if (field === "tour.home_by") return value === "own" ? "on your own" : "find a flight";
  if (typeof value === "boolean") return value ? "on" : "off";
  if (field === "origin" || field === "destination") return either(value as string);
  if (field === "date_mode") return value === "pairs" ? "known dates" : "flexible";
  if (field === "dates.flex.months") return list((value as string[]).map(monthName));
  if (field === "dates.flex.leave_on" || field === "dates.flex.home_on") return list((value as string[]).map(cap));
  if (field === "dates.patterns") return (value as { depart: string; return: string }[]).map((p) => `${cap(p.depart)} to ${cap(p.return)}`).join(", ");
  if (field === "dates.pairs") return (value as [string, string][]).map(([a, b]) => `${date(a)} to ${date(b)}`).join("; ");
  if (field === "dates.start" || field === "dates.end" || field === "dates.flex.around") return date(value as string);
  if (field.endsWith("_dates")) return (value as string[]).map(date).join("; ");
  if (field === "prefs.exclude_carriers" || field === "prefs.only_carriers") return (value as string[]).map(airlineName).join(", ");
  if (field === "monitor.times") return (value as string[]).map((t) => (t ? timeName(t) : "…")).join(", ");
  if (field === "prefs.max_stops") return value === 0 ? "nonstop" : `${value} stop${value === 1 ? "" : "s"}`;
  if (NO_LIMIT.includes(field)) return `${value} hours`;
  if (DOLLARS.includes(field)) return exactMoney(Number(value));
  return Array.isArray(value) ? value.join(", ") : String(value);
}

/** A trip as it comes from the server, with flexible dates filled in. One saved before there were any keeps searching all of its dates. */
export function toForm(t: Trip): { trip: Trip; mode: DateMode } {
  const { dates } = t, going = t.outbound_dates?.length > 0 && !t.inbound_dates?.length && !dates.pairs.length && !dates.patterns.length && !dates.flex;
  const mode = !dates.flex && (going || (dates.pairs.length && !dates.patterns.length)) ? "pairs" : "patterns";
  return { trip: { ...t, ...(t.tour && { tour: withTimes(t.tour) }), dates: { ...dates, flex: { ...FLEX, all: dates.patterns.length > 0, one_way: going, ...dates.flex } } }, mode };
}

/** A trip that only goes there, like `one_way` in config.py. */
export const isOneWay = (t: Trip) => !t.tour && (t.dates.flex?.one_way ?? (t.outbound_dates.length > 0 && !t.inbound_dates.length && !t.dates.pairs.length && !t.dates.patterns.length));

/** The dates as they are saved: those of the active kind only, without rows that are still blank. */
export function activeDates(form: FormState): Pick<Trip, "dates" | "outbound_dates" | "inbound_dates"> {
  const { dates, date_mode } = form, flex = flexOf(form), days = (d: string[] | undefined) => (d ?? []).filter(Boolean);
  const exact = date_mode === "pairs", weekends = !exact && !flex.one_way && !flex.nights;
  return {
    dates: {
      ...dates, exclude_dates: days(dates.exclude_dates), flex: exact ? null : flex, patterns: weekends ? dates.patterns : [],
      extend_through_holidays: !exact && dates.extend_through_holidays,
      ...(exact || flex.months.length || flex.around ? { start: null, end: null } : {}), pairs: flex.one_way ? [] : dates.pairs.filter(([a, b]) => (exact ? a || b : a && b)),
    },
    outbound_dates: days(form.outbound_dates), inbound_dates: flex.one_way ? [] : days(form.inbound_dates),
  };
}
