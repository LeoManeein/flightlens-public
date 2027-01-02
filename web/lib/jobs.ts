"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, problems, api, Job, RunCost, PickedFlights, PickedPlan, RunSummary, SearchCost, startJob, waitForJob } from "@/lib/api";
import { grouped, money, plural } from "@/lib/format";

export type JobKind = "search" | "verify" | "track";

/** Start a job, or follow one that is already running, until it is done. */
export function useTripJob(onDone?: () => void) {
  const [job, setJob] = useState<Job | null>(null);
  const [done, setDone] = useState<RunSummary | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const live = useRef(true);
  const following = useRef<number | null>(null);
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, []);

  const follow = useCallback(async (j: Job) => {
    if (following.current === j.id) return;
    following.current = j.id;
    setJob(j);
    setDone(null);
    setError(null);
    try {
      await waitForJob(j.id, (x) => { if (live.current && x.status === "running") setJob(x); });
      const { runs } = await api<{ runs: RunSummary[] }>(`/api/jobs?limit=20&trip=${encodeURIComponent(j.trip ?? "")}`);
      if (live.current) { setDone(runs.find((r) => r.id === j.id) ?? null); onDone?.(); }
    } catch {
      if (live.current) setError("Lost touch with FlightLens. The search may still be running; reload to see.");
    } finally {
      following.current = null;
      if (live.current) setJob(null);
    }
  }, [onDone]);

  const run = useCallback(async (trip: string, kind: JobKind, selection?: PickedPlan | PickedFlights) => {
    setStarting(true);
    setDone(null);
    setError(null);
    try {
      const j = await startJob(trip, kind, { selection });
      setStarting(false);
      await follow(j);
    } catch (e) {
      const why = e instanceof ApiError && e.status === 409 ? problems(e)[0] : "That didn’t start. Check that FlightLens is running, then try again.";
      if (live.current) { setStarting(false); setError(why); }
    }
  }, [follow]);
  return { job, done, error, run, follow, busy: starting || job != null };
}

export const paidSearches = (n: number) => `${grouped(n)} paid ${n === 1 ? "search" : "searches"}`;

/** A search button's words with what it costs: "Search now, free". Undefined: the cost isn't known yet, so nothing is claimed
 *  and the button must be off, because a friend's search is paid. */
export const withCost = (words: string, cost: SearchCost | null | undefined) =>
  cost === undefined ? words : `${words}, ${cost ? paidSearches(cost.owner ? ownerPays(cost) : cost.search.uses) : "free"}`;
/** What the owner's search pays for. */
export const ownerPays = (cost: SearchCost) => (cost.owner ? cost.owner.estimates + cost.owner.long : 0);

/** What a friend's limit leaves out of a run, or null if it covers everything. */
export function leftOut(c: RunCost, what = "date choice"): string | null {
  if (c.covered < c.dates) return `Covers ${c.covered} of ${plural(c.dates, what)}. Searching everything takes ${c.needs}.`;
  return !c.round_trips && c.needs > c.uses ? `Leaves out round-trip fares, which can be cheaper. Including them takes ${c.needs}.` : null;
}

/** Dates left out to stay within the run's limit (search.NOT_SEARCHED), which isn't a failed search. */
export const notSearched = (errors: string[]) => errors.length > 0 && errors.every((e) => e.includes("not searched, to stay within"));

/** How many of a run's date choices its limit left out. The rest of the unpriced ones got no answer. */
export function overLimit(r: Job & { over_limit?: number }): number {
  if (r.over_limit != null) return r.over_limit;
  const m = r.detail?.match(/searched (\d+) of (\d+) date choices to stay within the limit/);
  return m ? Number(m[2]) - Number(m[1]) : 0;
}

/** What a run searched, counted: "3 date choices", or for a trip with several stops "3 flight searches". */
export const searchCount = (r: { tour?: unknown }, n: number) => (r.tour ? `${n} flight ${n === 1 ? "search" : "searches"}` : plural(n, "date choice"));

/** Several stops: how many of the flights asked about have a price from the airline. */
export const confirmedCount = (r: RunSummary) => `The airlines confirmed ${r.tickets_confirmed ?? 0} of ${plural(r.checked, "ticket")}`;

export const tooFew = (r: Job) => !!r.detail?.startsWith("not enough paid searches");

export const failedAll = (r: RunSummary) => r.dates_total + r.one_way_total > 0 && r.dates_failed + r.one_way_failed === r.dates_total + r.one_way_total;

/** Several stops: no price, and at least one flight wasn't checked. That is unknown, not "nothing fits". */
export const noTotal = (r: RunSummary) => !!r.tour && r.dates_failed > 0;

/** Checks with the airline that got no answer: their prices are unknown, which isn't the same as no airline price. */
export const checksFailed = (r: RunSummary) => (r.checks_failed ? `${r.checks_failed} of ${plural(r.checked, "airline check")} failed` : null);

/** Why a run that was asked to confirm prices didn't try, or null. */
export function notConfirmed(r: RunSummary): string | null {
  if (r.job === "search" || r.checked || r.reused || !r.detail?.includes("seller check skipped")) return null;
  return r.detail.includes("not set") ? "paid checks aren’t set up" : "there weren’t enough paid checks to use";
}

/** One plain sentence for a finished or running job. */
export function runText(r: RunSummary): string {
  const total = r.dates_total + r.one_way_total, failed = r.dates_failed + r.one_way_failed;
  if (r.status === "running") return r.job === "verify" ? "Confirming prices with the airlines now" : "Searching now";
  if (r.status === "skipped" && tooFew(r)) return "Nothing was searched, because there aren’t enough paid searches to use";
  if (r.status === "skipped") return "Skipped, because another search for this trip was already running";
  if (r.status === "failed") {
    if (r.detail?.includes("no saved search")) return "Nothing to confirm yet. Search first";
    if (r.detail?.includes("not in the latest search any more")) return "Nothing was confirmed, because the latest search found other flights. Pick them again";
    if (r.detail?.includes("SerpApi no longer accepts")) return "Nothing was searched. SerpApi no longer accepts your key, so add a new one in Settings";
    return r.detail?.includes("interrupted") ? "Stopped before it finished" : "Something went wrong, so prices weren’t checked";
  }
  const skipped = notConfirmed(r);
  const unanswered = r.checks_failed ? `. ${checksFailed(r)}, so ${r.checks_failed === 1 ? "that price is" : "those prices are"} unknown` : "";
  if (r.job === "verify") return !r.checked ? `No prices were confirmed${skipped ? `, because ${skipped}` : ""}` : r.checks_failed === r.checked ? "Couldn’t check with the airline. Prices are unknown"
    : r.tour ? confirmedCount(r) + unanswered
    : (r.confirmed_price == null && r.one_way_confirmed != null ? `Checked ${plural(r.checked, "option")} with the airline, lowest one-way ${money(r.one_way_confirmed)}`
      : r.confirmed_price != null ? `Checked ${plural(r.checked, "option")} with the airline, lowest ${money(r.confirmed_price)}` : `Checked ${plural(r.checked, "option")}. No airline price was confirmed`) + unanswered;
  if (!total) return "No dates left to search";
  if (failed === total) return `Couldn’t check ${total === 1 ? "these dates" : `any of the ${searchCount(r, total)}`}. Price unknown${r.job === "track" && !r.checked ? ", so there was nothing to confirm" : ""}`;
  const price = r.confirmed_price ?? r.price, before = r.confirmed_price != null ? r.previous_confirmed : r.previous_price;
  const over = overLimit(r), noAnswer = failed - over;
  const missed = (over ? `. ${over} of ${searchCount(r, total)} weren’t searched, to stay within the limit` : "") + (noAnswer > 0 ? `. Couldn’t check ${noAnswer} of ${total}` : "") + (skipped ? `. Prices weren’t confirmed, because ${skipped}` : unanswered);
  if (price == null && r.edited) return `Made ${searchCount(r, total)}, before you changed the trip${missed}`;
  // A plan needs every flight, so one search without an answer can hide the only plan there is.
  if (price == null && noTotal(r)) return `The total is unknown${missed}`;
  if (price == null) return (r.none_listed ? "No flights were listed" : r.dates_total ? "Nothing fits your rules" : `Checked ${plural(total, "one-way date")}${r.one_way_confirmed != null ? `, airline price ${money(r.one_way_confirmed)}` : ""}`) + missed;
  const move = before == null || Math.round(before) === Math.round(price) ? "" : `, ${price < before ? "down" : "up"} ${money(Math.abs(Math.round(price) - Math.round(before)))}`;
  return `${r.confirmed_price != null ? "Airline price" : "Lowest price"} ${money(price)}${move}${missed}`;
}
