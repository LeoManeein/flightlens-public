import { clock, list } from "@/lib/format";

/** Parts of the day a daily search can run in. The server decides the minute: keep these like WINDOWS in config.py. */
export const WINDOWS = [
  { id: "overnight", label: "Overnight", hours: "between 3 and 6:30 AM" },
  { id: "early morning", label: "Early morning", hours: "between 6:30 and 8:30 AM" },
  { id: "midday", label: "Midday", hours: "between 11 AM and 1 PM" },
  { id: "evening", label: "Evening", hours: "between 6 and 8 PM" },
];

export const windowOf = (times: string[]) => WINDOWS.find((w) => times.includes(w.id));

/** "overnight", "7 AM" */
export const timeName = (t: string) => (WINDOWS.some((w) => w.id === t) ? t : clock(t));

/** What follows "every day": " between 3 and 6:30 AM", " at 7 AM and 7 PM", or nothing without a time. */
export function whenDaily(times: string[]): string {
  const w = windowOf(times);
  return w ? ` ${w.hours}` : times.length ? ` at ${list(times.map(clock))}` : "";
}
