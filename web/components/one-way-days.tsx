"use client";
import { useRef, useState } from "react";
import { OfferRow } from "@/components/flights";
import { Results, SearchCost } from "@/lib/api";
import { day, money } from "@/lib/format";
import { moveFocus } from "@/lib/grid-keys";
import { notSearched, withCost } from "@/lib/jobs";

type Day = Results["outbound_only"][number];
const priceOf = (r: Day) => r.options.reduce<number | null>((low, o) => (o.fit_price == null ? low : Math.min(low ?? Infinity, o.fit_price)), null);

/** A one-way trip: its days with what each costs, and the flights of the chosen one. */
export function OneWayDays({ days, results, busy, cost, onRetry }: { days: string[]; results: Day[]; busy: boolean; cost: SearchCost | null | undefined; onRetry: () => void }) {
  const [picked, setPicked] = useState<string | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const rows = new Map(results.map((r) => [r.depart, r])), prices = results.map(priceOf).filter((p) => p != null), least = Math.min(...prices);
  const all = [...new Set([...days, ...rows.keys()])].sort();
  const top = all.find((d) => rows.has(d) && priceOf(rows.get(d)!) === least), current = picked && all.includes(picked) ? picked : top ?? all[0], row = rows.get(current);
  const note = (r?: Day) => (!r || notSearched([r.error ?? ""]) ? "Not searched" : r.status === "source_error" ? "Couldn’t check" : priceOf(r) != null ? "" : r.options.length ? "No carry-on fare" : r.status === "no_results" ? "None listed" : "Nothing fits");
  return (
    <section aria-label="Days" className="mt-5">
      <div ref={box} className="board loose" role="group" aria-label="Days">
        {all.map((d, i) => {
          const r = rows.get(d), price = r ? priceOf(r) : null, text = d === top && prices.length > 1 ? "Cheapest" : note(r);
          return (
            <button key={d} type="button" data-key={d} className={`cell ${d === top ? "top" : ""} ${price == null ? "unpriced" : ""}`} style={{ "--nth": i } as React.CSSProperties}
              aria-pressed={d === current} tabIndex={d === current ? 0 : -1} aria-label={[day(d), price != null && money(price), text].filter(Boolean).join(", ")}
              onClick={() => setPicked(d)} onKeyDown={(e) => moveFocus(e, box.current)}>
              <span className="cell-dates always">{day(d)}</span>
              <span className="num">{price != null ? money(price) : r?.status === "source_error" ? "?" : "–"}</span>
              <span className="cell-note">{text || "\u00a0"}</span>
            </button>
          );
        })}
      </div>
      <h2 className="mt-5">Flights on {day(current)}</h2>
      {!row ? <p className="text-muted">Not searched yet.</p> : row.status === "source_error" ? (
        <div>
          <p>{notSearched([row.error ?? ""]) ? "Not searched, to stay within this trip’s limit of paid searches." : "Couldn’t check, price unknown. There may be flights."} <button type="button" className="link" disabled={busy || cost === undefined} onClick={onRetry}>{busy ? "Searching…" : withCost("Try again", cost)}</button></p>
          {row.error && <details className="tech"><summary>Technical details</summary><code>{row.error}</code></details>}
        </div>
      ) : row.options.length ? row.options.map((o) => <OfferRow key={o.key + o.ticketing} offer={o} />)
        : <p className="text-muted">{row.status === "no_results" ? "The search worked and listed no flights." : "Flights were found, but none fit your rules."}</p>}
    </section>
  );
}
