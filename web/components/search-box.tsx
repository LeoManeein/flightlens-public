"use client";
import { useState } from "react";
import { Shown, ticketText } from "@/components/flights";
import { Button } from "@/components/kit";
import { Budget, Job, RunCost, RunSummary, SearchCost, Trip } from "@/lib/api";
import { ago, list, monthDay, plural } from "@/lib/format";
import { JobKind, leftOut, ownerPays, paidSearches, runText } from "@/lib/jobs";

/** The one place that starts a search. Each choice says what it does and what it can cost; the free one is preselected.
 *  A friend's searches are paid too, so theirs show the number they use and what the trip's limit leaves out. */
export function SearchBox({ trip, budget, cost: price, home, lastSearch, hasOptions, dates, checks, plan, looking, onConfirm, job, done, error, busy, onRun }: {
  trip: Trip; budget: Budget | null; cost: SearchCost | null | undefined; home: boolean | null; lastSearch: string | null; hasOptions: boolean; dates: number; checks?: number;  // for a trip with several stops: paid checks to confirm the cheapest plan and the watched one
  looking?: Shown | null; onConfirm?: (s: Shown) => void;  // the flights on the page of any other trip, to confirm only those
  plan?: { checks: number; watching: boolean; shown: boolean; loading: boolean };  // the plan on the page: what confirming it takes, and whether it can be
  job: Job | null; done: RunSummary | null; error: string | null; busy: boolean; onRun: (kind: JobKind) => void;
}) {
  const [mode, setMode] = useState<JobKind | "these">("search");
  const paid = price && price.owner ? null : price, extra = price?.owner, pays = price ? ownerPays(price) : 0;  // the owner's paid extras
  const why = extra ? `Uses ${paidSearches(pays)}${extra.estimates && extra.long ? `: ${extra.estimates} to estimate which dates are cheapest and ${extra.long} for round trips over 31 nights` : extra.estimates ? " to estimate which dates are cheapest" : " for round trips over 31 nights"}.` : "";
  const most = extra && Math.min(trip.monitor.max_calls_per_run, budget?.manual_available ?? 0);
  const short = extra && budget && extra.estimates > (most ?? 0) ? `${budget.manual_available < extra.estimates ? "Not enough paid searches are left this month" : `This trip allows ${trip.monitor.max_calls_per_run || "no"} paid searches a run`}, and estimating which dates are cheapest takes ${extra.estimates}.` : null;
  const tour = !!trip.tour, what = tour ? "plan" : "date choice", best = trip.monitor.verify_top;
  const confirms = plan?.shown ? plan.checks : checks;
  const chosenOnes = tour ? `the cheapest plan${plan?.watching ? " and the one you watch" : ""}` : `the best ${best}`;
  const each = (n?: number) => tour ? `Each flight takes 2 paid checks${n ? `, so ${n} for ${plan?.watching && n === checks ? "both plans" : "the whole plan"}` : ""}.` : "Each option takes 2 to 4 paid checks.";
  const limit = Math.min(trip.monitor.max_calls_per_run, budget?.manual_available ?? 0);
  const noPaid = !budget ? "Checking how many paid checks are left." : !budget.key_configured ? "Paid checks aren’t set up on this computer."
    : budget.manual_available < 2 ? "No paid checks left this month." : best < 1 ? "This trip is set to confirm no prices. You can change that in Edit trip."
      : trip.monitor.max_calls_per_run < 2 ? `Confirming a price takes at least 2 paid checks, and this trip allows ${trip.monitor.max_calls_per_run || "none"}. You can raise that in Edit trip.` : null;
  const fill = Math.min(10, limit);
  const cost = noPaid ? "Uses paid checks" : `Up to ${paid ? paidSearches(limit) : plural(limit, "paid check")}`;
  const uses = (c: RunCost) => `Uses ${paidSearches(c.uses)}${c.limit > c.uses ? `, or up to ${c.limit} if some must be asked again` : ""}.`;
  const cannot = paid === undefined ? "Checking what this costs." : !paid || paid.search.covered || !paid.search.dates ? null
    : `Searching one ${what} takes at least 2 paid searches, and this run may use ${paid.search.limit}. ${budget && budget.manual_available < 2 ? "Your SerpApi plan renews monthly." : "You can raise that in Edit trip."}`;
  // Each run asks first about the flights that have no airline price yet (services.tour_evaluations).
  const partly = (left: number, checks?: number) => tour && checks && left < checks ? ` This run has up to ${left} for that, so it can’t confirm every flight. Confirm again for the rest${checks > trip.monitor.max_calls_per_run ? ", or raise the limit in Edit trip" : ""}.` : "";
  const modes: { kind: JobKind | "these"; name: string; cost: string; text: string; off: string | null; go: string }[] = [
    { kind: "search", name: "Search only", cost: paid === undefined ? "" : paid ? paidSearches(paid.search.uses) : pays ? paidSearches(pays) : "Free",
      off: cannot ?? short ?? (home === false ? "Free searches run on your home computer, which isn’t connected. Wake it up to use this." : null), go: "Search",
      text: paid ? [uses(paid.search), leftOut(paid.search, what), "Who sells them stays unconfirmed."].filter(Boolean).join(" ") : `New prices for ${dates ? "every flight" : "the cheapest dates"}${!dates ? "" : tour ? `, in ${dates} ${dates === 1 ? "search" : "searches"}` : ` on ${dates > 1 ? `${dates === 2 ? "both" : `all ${dates}`} date choices` : "these dates"}`}. ${why && `${why} `}${extra && extra.long > (most ?? 0) ? `This run may use ${most}, so some long trips are only partly checked. ` : ""}Who sells them stays unconfirmed.` },
    { kind: "track", name: `Search and confirm ${chosenOnes}`, cost, off: cannot ?? short ?? noPaid, go: "Search and confirm",
      text: paid ? [`Uses ${paid.track.uses} to search and the rest to ask the airlines for their own price.`, leftOut(paid.track, what), tour ? "Confirming a flight takes 2." : "Confirming an option takes 2 to 4."].filter(Boolean).join(" ") + partly(limit - paid.track.uses, checks) : `Also asks the airlines for their own price${trip.prefs.carry_on_required ? " with a carry-on" : ""}. ${home === false ? `Your home computer isn’t connected, so up to ${fill} of the ${limit} go to searching.` : `If a free search fails, up to ${fill} of the ${limit} fill the gaps.`} ${why && `${why} These come out of the same limit. `}${each(checks)}${partly(limit, checks)}` },
    { kind: "verify", name: plan?.shown ? "Confirm the plan you’re looking at" : `Confirm ${chosenOnes} from the last search`, go: "Confirm",
      cost: plan?.shown && !noPaid ? `Up to ${paid ? paidSearches(Math.min(limit, plan.checks)) : plural(Math.min(limit, plan.checks), "paid check")}` : cost,
      off: noPaid ?? (hasOptions ? null : "Nothing to confirm yet. Search first."), text: plan?.loading ? "Loading the plan you picked." : `No new search. Uses the prices found ${ago(lastSearch)}. ${each(confirms)}${partly(limit, confirms)}` },
  ];
  if (looking) {
    const o = looking.offer, two = looking.key.includes(" || "), needs = !o ? 0 : o.itineraries.length === 2 && o.ticketing === "single_ticket" ? 3 : 2 * o.itineraries.length;
    modes.push({ kind: "these", name: `Confirm the ${two ? "flights" : "flight"} you’re looking at`, go: "Confirm", cost: noPaid || !o ? "Uses paid checks" : `Up to ${paid ? paidSearches(needs) : plural(needs, "paid check")}`,
      off: noPaid ?? (looking.loading ? null : !o ? `${two ? "These flights have" : "This flight has"} no price now, so there’s nothing to confirm.` : needs > limit ? `This takes ${needs} paid checks, and this run may use ${limit}. ${needs > trip.monitor.max_calls_per_run ? "You can raise that in Edit trip." : "The rest of this month’s are used."}` : null),
      text: looking.loading ? "Loading the flights you picked." : o ? `No new search. Asks for the airline’s own price of ${list(o.itineraries.map((i) => `${i.flights.join(", ")} on ${monthDay(i.depart)}`))}${two ? `, as ${ticketText(o).toLowerCase()}` : ""}.` : "" });
  }
  const chosen = modes.find((m) => m.kind === mode && !m.off) ?? modes[0], blocked = !!chosen.off || (chosen.kind === "these" && !!looking?.loading) || (chosen.kind === "verify" && !!plan?.loading);
  const working = job?.job === "verify" ? "Asking the airlines for their prices…"
    : `Searching ${tour ? "every flight of your trip" : !dates ? "your cheapest dates" : dates > 1 ? `${dates} date choices` : "your dates"} ${home ? "on your home computer" : paid || home === false ? "with SerpApi" : "from this computer"}. This can take a few minutes, and you can leave this page.`;
  return (
    <section className="box" aria-label="Search">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2>{lastSearch ? "Check prices again" : "Find prices"}</h2>
        <span className="text-sm text-muted">{busy ? "Working now" : lastSearch ? `Checked ${ago(lastSearch)}` : "Never searched"}</span>
      </div>
      <div role="radiogroup" aria-label="Kind of search" className="mt-1.5 mb-3.5">
        {modes.map((m) => (
          <label key={m.kind} className={`mode ${m.off ? "off" : ""}`}>
            <input type="radio" name="search-kind" checked={m === chosen} disabled={!!m.off || busy} onChange={() => setMode(m.kind)} />
            <span className={m === chosen ? "font-medium" : ""}>{m.name}</span>
            <span className={`whitespace-nowrap text-sm ${m.kind === "search" ? "font-medium" : "text-muted"}`}>{m.cost}</span>
            {(m.off || m === chosen) && <span className="mode-text">{m.off ?? m.text}</span>}
          </label>
        ))}
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Button disabled={busy || blocked} onClick={() => (chosen.kind !== "these" ? onRun(chosen.kind) : looking && onConfirm?.(looking))}>{busy ? "Working…" : chosen.go}</Button>
        {budget?.key_configured && <span className="text-sm text-muted">{paid ? paidSearches(budget.remaining) : plural(budget.remaining, "paid check")} left this month</span>}
      </div>
      {busy && <div className="working mt-3" />}
      <p className={`mt-3 text-sm ${busy || done || error ? "" : "text-muted"}`} role="status">
        {error ?? (busy ? working : done ? `${runText(done)}.${done.serp_calls ? ` Used ${plural(done.serp_calls, "paid check")}.` : ""}`
          : home ? "Free searches run on your home computer while it’s connected." : "")}
      </p>
      {done?.detail && !busy && <details className="tech mt-1"><summary>Technical details</summary><code>{done.detail}</code></details>}
    </section>
  );
}
