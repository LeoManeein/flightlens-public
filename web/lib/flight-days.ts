import { Tour } from "@/lib/api";

/** The first and last day a flight may leave: the same day twice when it is exact. Null: any day that fits, or not chosen yet. */
export type Days = [string, string] | null;

export const plusDays = (iso: string, n: number) => { const d = new Date(`${iso}T00:00:00Z`); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); };
export const daysFrom = (a: string, b: string) => Math.round((Date.parse(b) - Date.parse(a)) / 864e5);
export const isExact = (d: Days) => !!d && d[0] === d[1];
/** Every day of a range. */
export const everyDay = (d: Days) => (d ? Array.from({ length: daysFrom(...d) + 1 }, (_, n) => plusDays(d[0], n)) : []);

/** The days each flight of a trip may leave: from home, to each stop after the first, and home. */
export function flightDays(t: Tour): Days[] {
  const end = (day: string, until: string | null | undefined): Days => (day ? [plusDays(day, -t.flex_days), plusDays(until || day, t.flex_days)] : null);
  return [end(t.leave, t.leave_until), ...t.places.slice(1).map((p): Days => (p.by === "fly" && p.day ? [p.day, p.day_until || p.day] : null)), end(t.back, t.back_until)];
}

/** With the days of the first and last flight set. The same number of days either side of both is kept as that choice. */
export function withEnds(t: Tour, leave: Days, back: Days): Tour {
  const wide = leave && daysFrom(...leave), n = (wide ?? 0) / 2;
  if (wide && back && wide === daysFrom(...back) && (n === 1 || n === 2))
    return { ...t, leave: plusDays(leave![0], n), back: plusDays(back[0], n), flex_days: n, leave_until: null, back_until: null };
  const until = (d: Days) => (d && !isExact(d) ? d[1] : null);
  return { ...t, flex_days: 0, leave: leave?.[0] ?? "", leave_until: until(leave), back: back?.[0] ?? "", back_until: until(back) };
}

/** The same days of the first and last flight, from the middle of what was chosen, with this many either side. */
export function withFlex(t: Tour, flex_days: number): Tour {
  const [leave, back] = [flightDays(t)[0], flightDays(t)[t.places.length]].map((d) => (d ? plusDays(d[0], Math.round(daysFrom(...d) / 2)) : ""));
  return { ...t, leave, back, flex_days, leave_until: null, back_until: null };
}
