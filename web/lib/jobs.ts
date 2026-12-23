"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, Job, RunSummary, startJob, waitForJob } from "@/lib/api";
import { money, plural } from "@/lib/format";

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

  const run = useCallback(async (trip: string, kind: JobKind) => {
    setStarting(true);
    setDone(null);
    setError(null);
    try {
      const j = await startJob(trip, kind);
      setStarting(false);
      await follow(j);
    } catch {
      if (live.current) { setStarting(false); setError("That didn’t start. Check that FlightLens is running, then try again."); }
    }
  }, [follow]);
  return { job, done, error, run, follow, busy: starting || job != null };
}

export const failedAll = (r: RunSummary) => r.dates_total + r.one_way_total > 0 && r.dates_failed + r.one_way_failed === r.dates_total + r.one_way_total;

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
  if (r.status === "skipped") return "Skipped, because another search for this trip was already running";
  if (r.status === "failed") {
    if (r.detail?.includes("no saved search")) return "Nothing to confirm yet. Search first";
    return r.detail?.includes("interrupted") ? "Stopped before it finished" : "Something went wrong, so prices weren’t checked";
  }
  const skipped = notConfirmed(r);
  const unanswered = r.checks_failed ? `. ${checksFailed(r)}, so ${r.checks_failed === 1 ? "that price is" : "those prices are"} unknown` : "";
  if (r.job === "verify") return !r.checked ? `No prices were confirmed${skipped ? `, because ${skipped}` : ""}` : r.checks_failed === r.checked ? "Couldn’t check with the airline. Prices are unknown"
    : (r.confirmed_price == null && r.one_way_confirmed != null ? `Checked ${plural(r.checked, "option")} with the airline, lowest one-way ${money(r.one_way_confirmed)}`
      : r.confirmed_price != null ? `Checked ${plural(r.checked, "option")} with the airline, lowest ${money(r.confirmed_price)}` : `Checked ${plural(r.checked, "option")}. No airline price was confirmed`) + unanswered;
  if (!total) return "No dates left to search";
  if (failed === total) return `Couldn’t check ${total === 1 ? "these dates" : `any of the ${total} date choices`}. Price unknown${r.job === "track" && !r.checked ? ", so there was nothing to confirm" : ""}`;
  const price = r.confirmed_price ?? r.price, before = r.confirmed_price != null ? r.previous_confirmed : r.previous_price;
  const missed = (failed ? `. Couldn’t check ${failed} of ${total}` : "") + (skipped ? `. Prices weren’t confirmed, because ${skipped}` : unanswered);
  if (price == null) return (r.dates_total ? "Nothing fits your rules" : `Checked ${plural(total, "one-way date")}${r.one_way_confirmed != null ? `, airline price ${money(r.one_way_confirmed)}` : ""}`) + missed;
  const move = before == null || Math.round(before) === Math.round(price) ? "" : `, ${price < before ? "down" : "up"} ${money(Math.abs(Math.round(price) - Math.round(before)))}`;
  return `${r.confirmed_price != null ? "Airline price" : "Lowest price"} ${money(price)}${move}${missed}`;
}
