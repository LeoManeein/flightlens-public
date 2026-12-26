import type { Trip } from "@/lib/api";
import { clock, list } from "@/lib/format";

/** As the server names them (config.py). */
export const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"].map((name) => ({ id: name.slice(0, 3).toLowerCase(), name }));

/** Parts of the day an automatic search can run in. The server decides the minute: keep these like WINDOWS in config.py. */
export const WINDOWS = [
  { id: "overnight", label: "Overnight", hours: "between 3 and 6:30 AM" },
  { id: "early morning", label: "Early morning", hours: "between 6:30 and 8:30 AM" },
  { id: "midday", label: "Midday", hours: "between 11 AM and 1 PM" },
  { id: "evening", label: "Evening", hours: "between 6 and 8 PM" },
];

export const windowOf = (times: string[]) => WINDOWS.find((w) => times.includes(w.id));

/** "overnight", "7 AM" */
export const timeName = (t: string) => (WINDOWS.some((w) => w.id === t) ? t : clock(t));

/** "every day" or "every Tuesday" */
export const everyText = (weekday: string | null | undefined) => `every ${WEEKDAYS.find((d) => d.id === weekday)?.name ?? "day"}`;

/** What follows "every day": " between 3 and 6:30 AM", " at 7 AM and 7 PM", or nothing without a time. */
function whenDaily(times: string[]): string {
  const w = windowOf(times);
  return w ? ` ${w.hours}` : times.length ? ` at ${list(times.map(clock))}` : "";
}

/** "every Tuesday between 3 and 6:30 AM" */
export const whenRuns = (m: Trip["monitor"]) => everyText(m.weekday) + whenDaily(m.times.filter(Boolean));
