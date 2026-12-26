import { either } from "@/lib/airports";
import { airlineName } from "@/lib/airlines";
import { Trip, Window } from "@/lib/api";
import { windowText } from "@/lib/format";
import { everyText, timeName } from "@/lib/search-times";

export type DateMode = "patterns" | "pairs";
export type FormState = Trip & { date_mode: DateMode };
/** One field the assistant filled in. */
export type Change = { field: string; from: unknown; to: unknown };

const LABELS: Record<string, string> = {
  name: "Trip name", origin: "From", destination: "To", target_price: "Target price", date_mode: "Flexible or known dates",
  outbound_dates: "One-way dates going", inbound_dates: "One-way dates coming back",
  "dates.start": "Leave no earlier than", "dates.end": "Leave no later than", "dates.patterns": "Days away", "dates.pairs": "Exact dates",
  "dates.exclude_dates": "Dates to skip", "dates.extend_through_holidays": "Stay through long weekends",
  "outbound.depart_between": "Flight there leaves", "outbound.arrive_between": "Flight there lands", "outbound.arrive_same_day": "Flight there lands the same day",
  "return.depart_between": "Flight home leaves", "return.arrive_between": "Flight home lands", "return.arrive_same_day": "Flight home lands the same day",
  "prefs.max_stops": "Stops", "prefs.max_duration_hours": "Longest travel time", "prefs.min_hours_at_destination": "Time there, at least",
  "prefs.same_home_airport": "Fly home to the same airport", "prefs.other_city_home": "Fly home from another city",
  "prefs.exclude_carriers": "Airlines to skip", "prefs.carry_on_required": "Carry-on required", "prefs.pto_day_cost": "A day off work costs me",
  "prefs.extra_day_value": "An extra day there is worth", "monitor.enabled": "Search automatically", "monitor.weekday": "How often", "monitor.times": "When to search", "monitor.verify_top": "Options to check with the airline",
  "monitor.max_calls_per_run": "Most paid searches per run", "monitor.recheck_after_days": "Check again after days", "monitor.recheck_price_move": "Check again when the price moves by",
  "monitor.alerts": "Discord alerts", "monitor.alert_min_drop": "Alert again after a drop of",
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

/** A field's value in everyday words, for "was → now". */
export function show(field: string, value: unknown): string {
  if (field.endsWith("_between")) return windowText(value as Window);
  if (field === "monitor.weekday") return everyText(value as string | null);
  if (value == null || value === "" || (Array.isArray(value) && !value.length)) return NO_LIMIT.includes(field) ? "no limit" : "blank";
  if (typeof value === "boolean") return value ? "on" : "off";
  if (field === "origin" || field === "destination") return either(value as string);
  if (field === "date_mode") return value === "pairs" ? "known dates" : "flexible";
  if (field === "dates.patterns") return (value as { depart: string; return: string }[]).map((p) => `${cap(p.depart)} to ${cap(p.return)}`).join(", ");
  if (field === "dates.pairs") return (value as [string, string][]).map(([a, b]) => `${date(a)} to ${date(b)}`).join("; ");
  if (field === "dates.start" || field === "dates.end") return date(value as string);
  if (field.endsWith("_dates")) return (value as string[]).map(date).join("; ");
  if (field === "prefs.exclude_carriers") return (value as string[]).map(airlineName).join(", ");
  if (field === "monitor.times") return (value as string[]).map((t) => (t ? timeName(t) : "…")).join(", ");
  if (field === "prefs.max_stops") return value === 0 ? "nonstop" : `${value} stop${value === 1 ? "" : "s"}`;
  if (NO_LIMIT.includes(field)) return `${value} hours`;
  if (DOLLARS.includes(field)) return `$${value}`;
  return Array.isArray(value) ? value.join(", ") : String(value);
}

/** The dates of the active date type, without rows that are still blank: what is saved, and what the live list checks. */
export function activeDates({ dates, date_mode }: FormState): Trip["dates"] {
  const exclude_dates = dates.exclude_dates.filter(Boolean);
  return date_mode === "patterns" ? { ...dates, exclude_dates, pairs: [] }
    : { ...dates, exclude_dates, patterns: [], start: null, end: null, pairs: dates.pairs.filter(([a, b]) => a || b) };
}
