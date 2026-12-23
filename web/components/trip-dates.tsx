"use client";
import { useEffect, useState } from "react";
import { api, ApiError, Trip } from "@/lib/api";
import { day, nights, plural } from "@/lib/format";

export type TripDate = { depart: string; ret: string; long_weekend: string | null };
/** `trips` is null while the dates are incomplete, being checked or couldn't be checked: unknown, not "none".
 *  `previous` is the last list, kept on screen (dimmed) while new dates are checked. Nothing may be decided from it. */
export type DatePreview = { trips: TripDate[] | null; previous: TripDate[] | null; error: string | null };

/** The round trips these dates would search, worked out by the server with the same code as the search. */
export function useTripDates(dates: Trip["dates"] | null): DatePreview {
  const body = dates && JSON.stringify(dates);
  const [answer, setAnswer] = useState<{ body: string; trips: TripDate[] | null; error: string | null } | null>(null);
  useEffect(() => {
    if (!body) return;
    const abort = new AbortController();
    const wait = setTimeout(() => {
      api<{ trips: TripDate[] }>("/api/trip-dates", { method: "POST", body, signal: abort.signal })
        .then((r) => setAnswer({ body, trips: r.trips, error: null }))
        .catch((e) => {
          if (abort.signal.aborted) return;
          setAnswer({ body, trips: null, error: e instanceof ApiError && e.status === 422 ? "One of these dates isn’t valid." : "Couldn’t check these dates right now." });
        });
    }, 200);
    return () => { clearTimeout(wait); abort.abort(); };
  }, [body]);
  if (!body || !answer) return { trips: null, previous: null, error: null };
  return answer.body === body ? { ...answer, previous: null } : { trips: null, previous: answer.trips, error: null };
}

const SHOWN = 6;

export function TripDates({ complete, preview: { trips, previous, error } }: { complete: boolean; preview: DatePreview }) {
  const [all, setAll] = useState(false);
  const listed = (complete && (trips ?? previous)) || [];
  const title = !complete ? "Fill in the dates to see which dates this searches."
    : error ?? (!trips ? "Checking dates…"
      : trips.length ? `Searches ${plural(trips.length, "date choice")}`
        : "No dates match. They may be past, skipped, or miss the days you picked.");
  return (
    <div className="box">
      <p aria-live="polite" className={trips || error ? "font-medium" : "text-muted"}>{title}</p>
      {listed.length > 0 && (
        <ul className={`mt-2 transition-opacity ${trips ? "" : "opacity-50"}`} aria-hidden={!trips}>
          {(all ? listed : listed.slice(0, SHOWN)).map((t) => (
            <li key={t.depart + t.ret} className="flex items-baseline justify-between gap-2.5 border-t border-line py-1.5">
              <span>{day(t.depart)} to {day(t.ret)}</span>
              <span className={`text-right text-sm ${t.long_weekend ? "font-medium" : "text-muted"}`} title={t.long_weekend ?? undefined}>{t.long_weekend ? "Long weekend" : plural(nights(t), "night")}</span>
            </li>
          ))}
        </ul>
      )}
      {listed.length > SHOWN && (
        <button type="button" onClick={() => setAll(!all)} className="link mt-1 text-sm">{all ? "Show fewer" : `Show ${listed.length - SHOWN} more`}</button>
      )}
    </div>
  );
}
