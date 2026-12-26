export const money = (n: number | null | undefined) =>
  n == null ? "—" : n.toLocaleString("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });

export const hm = (iso: string) => iso.slice(11, 16);

export const day = (iso: string) =>
  new Date(`${iso.slice(0, 10)}T12:00:00`).toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" });

export const when = (iso: string | null | undefined) =>
  iso ? new Date(iso).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : "never";

export const dur = (min: number) => `${Math.floor(min / 60)}h${String(min % 60).padStart(2, "0")}`;

export function ago(iso: string | null | undefined): string {
  if (!iso) return "never";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 90) return "just now";
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 129600) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} days ago`;
}

export function stay(h: number | null | undefined): string {
  if (h == null) return "—";
  const total = Math.round(h);  // round first so 71.9 h reads "3d 0h", not "2d 24h"
  return total >= 48 ? `${Math.floor(total / 24)}d ${total % 24}h` : `${total}h`;
}

export const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

/** "Jan 1" */
export const monthDay = (iso: string) => new Date(`${iso.slice(0, 10)}T12:00:00`).toLocaleDateString("en-US", { month: "short", day: "numeric" });
export const weekday = (iso: string, style: "short" | "long" = "short") => new Date(`${iso.slice(0, 10)}T12:00:00`).toLocaleDateString("en-US", { weekday: style });
export const nights = (t: { depart: string; ret: string }) => Math.round((Date.parse(t.ret) - Date.parse(t.depart)) / 864e5);

/** "7 h 40 min" */
export const longDur = (min: number) => [Math.floor(min / 60) && `${Math.floor(min / 60)} h`, min % 60 && `${min % 60} min`].filter(Boolean).join(" ") || "0 min";

/** "7 AM", "7:30 AM" from "07:00" or an ISO date and time */
export function clock(time: string): string {
  const [h, m] = (time.includes("T") ? time.slice(11) : time).split(":").map(Number);
  return `${h % 12 || 12}${m ? `:${String(m).padStart(2, "0")}` : ""} ${h < 12 ? "AM" : "PM"}`;
}

/** "6 PM or later", "by 9 PM", "between 6 AM and 12 PM", or "any time" */
export function windowText(w: { start: string | null; end: string | null } | null): string {
  if (!w || !(w.start || w.end)) return "any time";
  return w.start && w.end ? `between ${clock(w.start)} and ${clock(w.end)}` : w.start ? `${clock(w.start)} or later` : `by ${clock(w.end!)}`;
}

/** A saved moment as an ISO date and time on the viewer's own clock, for clock() and monthDay(). Never for flight times: those are airport-local. */
export function onMyClock(iso: string): string {
  const t = new Date(iso);
  return new Date(t.getTime() - t.getTimezoneOffset() * 60000).toISOString().slice(0, 19);
}

/** "today, 7 AM", "tomorrow, 7 AM" or "Fri, Jan 1, 7 AM" */
export function dayAndTime(iso: string): string {
  const t = new Date(iso);
  const time = clock(`${t.getHours()}:${t.getMinutes()}`);
  const start = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const days = Math.round((start(t) - start(new Date())) / 864e5);
  const name = days === 0 ? "today" : days === 1 ? "tomorrow" : days === -1 ? "yesterday" : t.toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" });
  return `${name}, ${time}`;
}

export const list = (items: string[]) => items.length < 2 ? items.join("") : `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
