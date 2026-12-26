"use client";
import { History } from "@/lib/api";
import { day, money, monthDay, onMyClock, plural, when } from "@/lib/format";

const SHOWN = 60;

/** Best price per search, or with `flights` the price of the same flights in each. Thick: confirmed by an airline. Thin: search price. "?": that search got no answer. */
export function PriceHistory({ runs: all, target, flights }: { runs: History["runs"]; target: number | null; flights?: "these flights" | "this flight" }) {
  const runs = all.slice(-SHOWN).map((r) => ({ ...r, started_at: onMyClock(r.started_at) }));
  const priced = runs.filter((r) => r.best_price != null || r.best_verified != null);
  if (!priced.length) return <p className="text-muted">{runs.length ? "No price found yet." : "Prices show up here as searches run."}</p>;
  const latest = priced[priced.length - 1], dayOf = (r: History["runs"][number]) => r.started_at.slice(0, 10);
  const missed = runs.slice(runs.indexOf(latest) + 1).filter((r) => r.failed || r.dates_failed).length;
  if (priced.every((r) => dayOf(r) === dayOf(latest))) return (
    <p>{latest.best_verified != null ? `The airline price was ${money(latest.best_verified)}` : `The ${flights ? "search" : "lowest"} price was ${money(latest.best_price)}, seller not confirmed,`} on {monthDay(latest.started_at)}.
      {missed > 0 && ` ${missed === 1 ? "A later search" : `${missed} later searches`} couldn’t check, so the price now is unknown.`}
      <span className="text-muted"> A chart appears once prices are found on a second day.</span></p>
  );
  const confirmed = runs.filter((r) => r.best_verified != null);
  // An airline can confirm a price in a run where no search price fit the rules.
  const useAirline = (!flights && confirmed.length > 1) || !runs.some((r) => r.best_price != null), key = useAirline ? "best_verified" : "best_price";
  const told = runs.filter((r) => r[key] != null), first = told[0], last = told[told.length - 1];
  const a = Math.round(first[key]!), b = Math.round(last[key]!), what = useAirline ? "airline price" : flights ? "search price" : "lowest price";
  const isToday = day(new Date(last.started_at).toLocaleDateString("en-CA")) === day(new Date().toLocaleDateString("en-CA"));

  const vals = priced.flatMap((r) => [r.best_price, r.best_verified]).filter((v): v is number => v != null);
  const near = target != null && target > Math.min(...vals) * 0.6 && target < Math.max(...vals) * 1.6;
  if (near) vals.push(target);
  const pad = Math.max(8, (Math.max(...vals) - Math.min(...vals)) * 0.12), lo = Math.min(...vals) - pad, hi = Math.max(...vals) + pad;
  const W = 420, H = 170, L = 46, R = 14;
  const x = (i: number) => (runs.length === 1 ? (L + W - R) / 2 : L + (i * (W - L - R)) / (runs.length - 1));
  const y = (v: number) => 12 + ((hi - v) / (hi - lo)) * (H - 42);
  const path = (k: "best_price" | "best_verified") => runs.map((r, i) => (r[k] == null ? "" : `${i && runs[i - 1][k] != null ? "L" : "M"}${x(i)} ${y(r[k]!)}`)).join("");
  // A price with no neighbor has no line, so it gets a dot.
  const alone = (k: "best_price" | "best_verified") => runs.flatMap((r, i) => (r[k] != null && runs[i - 1]?.[k] == null && runs[i + 1]?.[k] == null ? [[x(i), y(r[k]!)]] : []));
  const end = runs.indexOf(last), low = Math.min(...told.map((r) => r[key]!)), high = Math.max(...told.map((r) => r[key]!));
  return (
    <figure>
      <p>{told.length === 1 ? `The ${what} was ${money(b)} on ${monthDay(last.started_at)}.`
        : a === b ? <>The {what} is back at {money(b)}, the same as on {monthDay(first.started_at)}.</>
          : <>The {what} {isToday ? "" : "had "}{b < a ? isToday ? "fell" : "fallen" : isToday ? "rose" : "risen"} from {money(a)} to <b className={target != null && b <= target ? "text-hot" : ""}>{money(b)}</b> between {monthDay(first.started_at)} and {isToday ? "today" : monthDay(last.started_at)}.</>}</p>
      <svg viewBox={`0 0 ${W} ${H}`} className="mt-2.5 h-auto w-full text-[11px]" role="img"
        aria-label={`${flights ? `Price of ${flights}` : "Best price"} by search, from ${money(a)} on ${monthDay(first.started_at)} to ${money(b)} on ${monthDay(last.started_at)}.${near ? ` Target ${money(target)}.` : ""}`}>
        {near && <path d={`M${L} ${y(target)}H${W - R}`} stroke="var(--muted)" strokeDasharray="4 4" />}
        <path d={path("best_price")} fill="none" stroke="var(--muted)" strokeWidth="1.5" />
        <path d={path("best_verified")} fill="none" stroke="var(--ink)" strokeWidth="2.4" strokeLinejoin="round" />
        {alone("best_price").map(([cx, cy]) => <circle key={cx} cx={cx} cy={cy} r="2.2" fill="var(--muted)" />)}
        {alone("best_verified").map(([cx, cy]) => <circle key={cx} cx={cx} cy={cy} r="2.8" fill="var(--ink)" />)}
        {runs.map((r, i) => (r.failed ? <text key={r.id} x={x(i)} y={(y(low) + y(high)) / 2 + 4} textAnchor="middle" fill="var(--muted)">?</text> : null))}
        {near && <text x={L} y={y(target) + 14} fill="var(--muted)" stroke="var(--panel)" strokeWidth="4" paintOrder="stroke">Your target, {money(target)}</text>}
        <circle cx={x(end)} cy={y(last[key]!)} r="5" fill="var(--accent)" />
        {runs.map((r, i) => (
          <rect key={r.id} x={x(i) - 6} y="0" width="12" height={H - 20} fill="transparent">
            <title>{`${when(r.started_at)}: ${r.failed ? "couldn’t check" : `${r.best_verified != null ? `airline ${money(r.best_verified)}, ` : ""}${r.best_price != null ? `search ${money(r.best_price)}` : r.dates_failed ? "no price found" : flights ? `no price for ${flights}` : "nothing fit your rules"}${r.dates_failed ? `, couldn’t check ${plural(r.dates_failed, "date choice")}` : ""}`}`}</title>
          </rect>
        ))}
        <text x="0" y={y(high) + 4} fill="var(--muted)">{money(high)}</text>
        {y(low) - y(high) > 14 && <text x="0" y={y(low) + 4} fill="var(--ink)">{money(low)}</text>}
        <text x={L} y={H - 2} fill="var(--muted)">{monthDay(runs[0].started_at)}</text>
        {runs.length > 1 && <text x={W - R} y={H - 2} textAnchor="end" fill="var(--muted)">{monthDay(runs[runs.length - 1].started_at)}</text>}
      </svg>
      <figcaption className="text-sm text-muted">
        {!confirmed.length ? "Search prices, seller not confirmed." : <>Thick line: confirmed by the airline. Thin line: {flights ? "the search price" : "lowest search price"}, seller not confirmed.</>}{runs.some((r) => r.failed) && " ? means that search got no answer."}
        {all.length > SHOWN && ` Showing the last ${SHOWN} searches.`}
      </figcaption>
    </figure>
  );
}
