"use client";
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/kit";
import { api, ApiError, FlexPlan, Trip } from "@/lib/api";
import { day, list, nights, plural } from "@/lib/format";
import { paidSearches } from "@/lib/jobs";

/** `ret` is the leaving day itself one way. */
export type TripDate = { depart: string; ret: string; long_weekend: string | null };
/** `trips` is null while the dates are incomplete, too many to search in full, being checked or couldn't be checked: unknown, not
 *  "none". `previous` is the last list, kept on screen (dimmed) while new dates are checked. Nothing may be decided from it.
 *  `plan`: what flexible dates come to. `was`: the last one, to keep the page still meanwhile. */
export type DatePreview = { trips: TripDate[] | null; previous: TripDate[] | null; error: string | null; plan: FlexPlan | null; was: FlexPlan | null };
type Answer = { trips: (Omit<TripDate, "ret"> & { ret: string | null })[] | null } & Partial<FlexPlan>;
const NOTHING: DatePreview = { trips: null, previous: null, error: null, plan: null, was: null };

/** The trips these dates would search, worked out by the server with the same code as the search. `chosen`: the ones picked from
 *  price estimates, sent along to learn which still fit, but not a reason to ask again. */
export function useTripDates(dates: Trip["dates"] | null, chosen: [string, string][]): DatePreview {
  const body = dates && JSON.stringify({ ...dates, pairs: dates.flex ? [] : dates.pairs });
  const picked = useRef(chosen);
  useEffect(() => { picked.current = chosen; });
  const [answer, setAnswer] = useState<{ body: string; trips: TripDate[] | null; plan: FlexPlan | null; error: string | null } | null>(null);
  useEffect(() => {
    if (!body) return;
    const abort = new AbortController();
    const wait = setTimeout(() => {
      const asked = JSON.parse(body) as Trip["dates"];
      api<Answer>("/api/trip-dates", { method: "POST", body: JSON.stringify(asked.flex ? { ...asked, pairs: picked.current } : asked), signal: abort.signal })
        .then((r) => setAnswer({ body, trips: r.trips?.map((t) => ({ ...t, ret: t.ret ?? t.depart })) ?? null, plan: asked.flex ? r as FlexPlan : null, error: null }))
        .catch((e) => {
          if (abort.signal.aborted) return;
          setAnswer({ body, trips: null, plan: null, error: e instanceof ApiError && e.status === 422 ? "One of these dates isn’t valid." : "Couldn’t check these dates right now." });
        });
    }, 200);
    return () => { clearTimeout(wait); abort.abort(); };
  }, [body]);
  if (!body || !answer) return NOTHING;
  return answer.body === body ? { ...answer, previous: null, was: answer.plan } : { ...NOTHING, previous: answer.trips, was: answer.plan };
}

const SHOWN = 6;

function DateList({ trips, dim }: { trips: TripDate[]; dim?: boolean }) {
  const [all, setAll] = useState(false);
  return (
    <>
      <ul className={`mt-2 transition-opacity ${dim ? "opacity-50" : ""}`} aria-hidden={dim}>
        {(all ? trips : trips.slice(0, SHOWN)).map((t) => (
          <li key={t.depart + t.ret} className="flex items-baseline justify-between gap-2.5 border-t border-line py-1.5">
            <span>{day(t.depart)}{t.ret !== t.depart && ` to ${day(t.ret)}`}</span>
            <span className={`text-right text-sm ${t.long_weekend ? "font-medium" : "text-muted"}`} title={t.long_weekend ?? undefined}>{t.long_weekend ? "Long weekend" : t.ret === t.depart ? "" : plural(nights(t), "night")}</span>
          </li>
        ))}
      </ul>
      {trips.length > SHOWN && (
        <button type="button" onClick={() => setAll(!all)} className="link mt-1 text-sm">{all ? "Show fewer" : `Show ${trips.length - SHOWN} more`}</button>
      )}
    </>
  );
}

/** Exact dates: the trips they search. */
export function TripDates({ complete, preview: { trips, previous, error }, paid }: { complete: boolean; preview: DatePreview; paid: number }) {
  const listed = (complete && (trips ?? previous)) || [];
  const title = !complete ? "Fill in the dates to see which dates this searches."
    : error ?? (!trips ? "Checking dates…" : trips.length ? `Searches ${plural(trips.length, "date choice")}` : "No dates match. They may be past or skipped.");
  return (
    <div className="box">
      <p aria-live="polite" className={trips || error ? "font-medium" : "text-muted"}>{title}</p>
      {listed.length > 0 && <DateList trips={listed} dim={!trips} />}
      {listed.length > 0 && paid > 0 && <p className="hint">Each search uses up to {paidSearches(paid)}.</p>}
    </div>
  );
}

/** Flexible dates: every trip is searched when there are few. Otherwise prices come first, and what they cost is on the button. */
export function FlexBox({ preview, one, weekends, friend, estimates, stale, loading, problem, kept, weighs, onLoad, onAll }: {
  preview: DatePreview; one: boolean; weekends: boolean; friend: boolean; estimates: boolean; stale: boolean; loading: boolean; problem: string | null;
  kept: number;  // trips already chosen, which are searched whether or not the estimates are looked at again
  weighs: boolean; onLoad: () => void; onAll: (all: boolean) => void;
}) {
  const plan = preview.plan ?? preview.was, unit = one ? "day" : "trip", key = friend ? " from your SerpApi key" : "";
  if (preview.error || !plan) return <div className="box"><p aria-live="polite" className={preview.error ? "font-medium" : "text-muted"}>{preview.error ?? "Checking dates…"}</p></div>;
  if (plan.problem) return <div className="box"><p aria-live="polite" className="font-medium">{plan.problem}</p></div>;
  if (plan.direct) return (
    <div className="box">
      <p aria-live="polite" className="font-medium">{plan.count === 1 ? `1 ${unit}, searched in full` : `${plural(plan.count, unit)}, all searched in full`}</p>
      <p className="mt-1 text-sm text-muted">You’ll see the flights and the price for {plan.count === 1 ? "it" : "every one"}. {plan.paid ? `Each search uses up to ${paidSearches(plan.paid)}${key}.` : "Searching is free."}</p>
      <DateList trips={(plan.trips ?? []).map((t) => ({ ...t, ret: t.ret ?? t.depart }))} dim={!preview.plan} />
      {friend && plan.all_paid != null && <Button className="mt-3" onClick={() => onAll(false)}>Compare prices first instead</Button>}
    </div>
  );
  const done = estimates && !stale, some = plan.lengths.length > plan.sampled.length;
  return (
    <div className="box">
      <p aria-live="polite" className="font-medium">{plural(plan.count, `possible ${unit}`)}</p>
      <p className="mt-1">That’s too many to search in full, so narrow them down by price first.</p>
      <ol className="steps">
        <li>See a price estimate for each {weekends ? "weekend" : "leaving day"}.</li>
        <li>Keep up to {plan.cap} {unit}s. We start you with the {weighs ? "best value for the days off they take" : "cheapest"}.</li>
        <li>Save, and we search those for real flights.</li>
      </ol>
      {stale && <p className="mt-3 font-medium">You changed the trip, so the prices below are out of date.</p>}
      {done ? <p className="mt-3 font-medium">Estimates are below.</p>
        : <Button kind="go" className="mt-3" disabled={loading || !preview.plan} onClick={onLoad}>{loading ? "Getting estimates…" : `${stale ? "Update estimates" : "Show price estimates"}, ${paidSearches(plan.estimate_paid)}`}</Button>}
      {problem && <p role="alert" className="mt-2 text-sm font-medium">{problem}</p>}
      <p className="hint">
        {some && `Covers ${plan.sampled.length} of the ${plan.lengths.length} lengths: ${list(plan.sampled.map(String))} nights. `}
        {!done && (kept ? `Without them, the ${plural(kept, unit)} you already chose ${kept === 1 ? "is" : "are"} searched.` : `If you save without them, the first search takes them and picks the ${weighs ? "best" : "cheapest"} ${plan.automatic} ${unit}s.`)}
        {weekends && " Choosing fewer weekends avoids this."}
      </p>
      {friend && plan.all_paid != null && <Button className="mt-3" onClick={() => onAll(true)}>Search all for up to {paidSearches(plan.all_paid)}</Button>}
    </div>
  );
}
