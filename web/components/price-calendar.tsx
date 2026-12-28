"use client";
import { useRef, useState } from "react";
import { Remove } from "@/components/form-controls";
import { Button, Pill } from "@/components/kit";
import { DaysOff, Estimates, FlexPlan, FlexTrip, Trip } from "@/lib/api";
import { ago, clock, day, money, monthDay, nights as nightsOf, plural, weekday } from "@/lib/format";
import { moveFocus } from "@/lib/grid-keys";
import { WEEKDAYS } from "@/lib/search-times";
import { monthName } from "@/lib/trip-fields";
import { daysOff } from "@/lib/trips";

type Priced = Estimates["prices"][number];
export const tripKey = (t: FlexTrip) => `${t.depart}|${t.ret ?? ""}`;
const span = (t: FlexTrip) => (t.ret ? `${day(t.depart)} to ${day(t.ret)}` : day(t.depart));
const stay = (t: FlexTrip) => (t.ret ? plural(nightsOf({ depart: t.depart, ret: t.ret }), "night") : "One way");
const utc = (iso: string) => new Date(`${iso}T12:00:00Z`);
const weekdayOf = (iso: string) => (utc(iso).getUTCDay() + 6) % 7;
const plus = (iso: string, n: number) => { const d = utc(iso); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); };
export const offText = (d: DaysOff | undefined) => (!d ? "" : d[0] === d[1] ? daysOff(d[0]) : `${d[0]} or ${plural(d[1], "day")} off`);
type Weights = Pick<Trip["prefs"], "pto_day_cost" | "extra_day_value">;
/** An estimate with its days off and nights there weighed. The same sum as `value` in flexible.py. */
const valueOf = (t: Priced, w: Weights) => t.price! + (t.days_off?.[0] ?? 0) * w.pto_day_cost - (t.ret ? nightsOf({ depart: t.depart, ret: t.ret }) : 0) * w.extra_day_value;
/** The best trip of each of the `most` best leaving days, by date. */
export function bestOf(prices: Priced[], w: Weights, most: number): Priced[] {
  const ofDay = new Map<string, Priced>();
  for (const p of prices) { const b = ofDay.get(p.depart); if (p.price != null && (!b || valueOf(p, w) < valueOf(b, w))) ofDay.set(p.depart, p); }
  return [...ofDay.values()].sort((a, b) => valueOf(a, w) - valueOf(b, w) || a.depart.localeCompare(b.depart)).slice(0, most).sort((a, b) => a.depart.localeCompare(b.depart));
}
const LEVELS = { low: ", within 10% of the cheapest", high: ", among the most expensive", "": "" };
type Level = keyof typeof LEVELS;

/** Green within 10% of the cheapest. Red for the top quarter, but only where it costs at least 25% more. */
function levels(prices: number[]): (price: number | null) => Level {
  const sorted = [...prices].sort((a, b) => a - b), least = sorted[0], quarter = sorted[Math.floor(sorted.length * 0.75)];
  return (p) => (p == null ? "" : p <= least * 1.1 ? "low" : p >= least * 1.25 && p >= quarter ? "high" : "");
}

/** Google's price estimates, to choose which trips to search. They have no flights, so nothing here is a price to book. */
export function PriceCalendar({ estimates, plan, months, one, weekends, picks, auto, weights, note, stale, loading, runs, onToggle, onCheapest }: {
  estimates: Estimates | null; plan: FlexPlan; months: string[]; one: boolean; weekends: boolean; picks: FlexTrip[]; auto: string[]; weights: Weights; note: string | null;
  stale: boolean; loading: boolean; runs: string; onToggle: (t: Priced) => void; onCheapest: () => void;
}) {
  const [open, setOpen] = useState<string | null>(null);  // the leaving day whose lengths are shown
  const [at, setAt] = useState<string | null>(null);  // the cell the Tab key comes to
  const box = useRef<HTMLDivElement>(null);
  const prices = loading ? [] : estimates?.prices ?? [];
  const byDay = new Map<string, Priced[]>();
  for (const p of prices) byDay.set(p.depart, [...(byDay.get(p.depart) ?? []), p]);
  const weighs = !one && (weights.pto_day_cost > 0 || weights.extra_day_value > 0);
  const top = new Map(bestOf(prices, weights, Infinity).map((p) => [p.depart, p]));
  const low = (d: string) => top.get(d)?.price ?? null;
  const single = [...byDay.values()].every((p) => p.length === 1);  // one length of stay, so a press chooses the trip
  const level = levels((weekends ? prices.map((p) => p.price) : [...byDay.keys()].map(low)).filter((p) => p != null));
  const chosen = new Set(picks.map(tripKey)), pricedAs = new Map(prices.map((p) => [tripKey(p), p]));
  const first = weekends ? prices[0] && tripKey(prices[0]) : prices[0]?.depart;
  const stop = at ?? first;

  const cell = (key: string, price: number | null, on: boolean, name: string, head: React.ReactNode, press: () => void, off?: DaysOff, expanded?: boolean) => (
    <button key={key} type="button" data-key={key} className={`d ${level(price)}`} aria-pressed={on} aria-expanded={expanded} tabIndex={key === stop ? 0 : -1}
      aria-label={`${name}, ${price == null ? "no estimate" : `about ${money(price)}${LEVELS[level(price)]}`}${weighs && off ? `, ${offText(off)}` : ""}`}
      onFocus={() => setAt(key)} onKeyDown={(e) => moveFocus(e, box.current)} onClick={press}>
      {head}<span>{price == null ? "?" : price >= 10000 ? `$${(price / 1000).toFixed(1)}k` : money(price)}</span>{weighs && off && <small aria-hidden>{off[0] === off[1] ? off[0] : `${off[0]}–${off[1]}`}<em> off</em></small>}{on && <i aria-hidden>✓</i>}
    </button>
  );
  const waiting = (key: string, head?: React.ReactNode) => <div key={key} className="d wait">{head}<span>&nbsp;</span></div>;

  const shapes = [...new Map(prices.map((p) => [`${weekdayOf(p.depart)}-${p.ret}`.slice(0, 1) + nightsOf(p as { depart: string; ret: string }), p])).entries()]
    .sort(([, a], [, b]) => weekdayOf(b.depart) - weekdayOf(a.depart) || nightsOf(a as { depart: string; ret: string }) - nightsOf(b as { depart: string; ret: string }));
  const weeks = plan.weeks.filter((w) => w.on);
  const grid = weekends ? (
    <div className="wkgrid" style={{ "--n": loading ? 1 : shapes.length } as React.CSSProperties}>
      <small />{loading ? <small>&nbsp;</small> : shapes.map(([k, p]) => <small key={k}>{weekday(p.depart)} to {weekday(p.ret!)}</small>)}
      {weeks.map((w) => [
        <small key={w.week} className="side">{monthDay(plus(w.week, 4))}{w.holiday && <span>{w.holiday === "Day off" ? "Your day off" : w.holiday}</span>}</small>,
        ...(loading ? [waiting(`${w.week} wait`)] : shapes.map(([k, s]) => {
          const depart = plus(w.week, weekdayOf(s.depart)), p = prices.find((x) => x.depart === depart && x.ret === plus(depart, nightsOf(s as { depart: string; ret: string })));
          return p ? cell(tripKey(p), p.price, chosen.has(tripKey(p)), span(p), null, () => onToggle(p), p.days_off) : <span key={w.week + k} />;
        })),
      ])}
    </div>
  ) : (
    <div className="months">
      {(loading ? months : [...new Set([...byDay.keys()].map((d) => d.slice(0, 7)))]).map((m) => {
        const [y, n] = m.split("-").map(Number), length = new Date(Date.UTC(y, n, 0)).getUTCDate();
        return (
          <div key={m} className="month">
            <h3>{monthName(m)}</h3>
            <div className="grid7">
              {WEEKDAYS.map((w) => <small key={w.id} aria-hidden>{w.name.slice(0, 2)}</small>)}
              {Array.from({ length: weekdayOf(`${m}-01`) }, (_, i) => <span key={i} />)}
              {Array.from({ length }, (_, i) => {
                const d = `${m}-${String(i + 1).padStart(2, "0")}`, found = byDay.get(d), head = <b>{i + 1}</b>;
                if (loading) return waiting(d, head);
                if (!found) return <div key={d} className="d off">{head}</div>;
                return single ? cell(d, found[0].price, chosen.has(tripKey(found[0])), span(found[0]), head, () => onToggle(found[0]), found[0].days_off)
                  : cell(d, low(d), found.some((p) => chosen.has(tripKey(p))), `Leave ${day(d)}`, head, () => setOpen(open === d ? null : d), top.get(d)?.days_off, open === d);
              })}
            </div>
          </div>
        );
      })}
    </div>
  );
  const lengths = !single && !weekends && open && byDay.get(open);
  const shownMonths = new Set((loading ? months : [...byDay.keys()]).map((d) => d.slice(0, 7))).size;
  const only = estimates && [estimates.origin && `from ${estimates.origin}`, estimates.destination && `to ${estimates.destination}`].filter(Boolean).join(" ");
  return (
    <div className={`calwrap rise ${!weekends && shownMonths === 1 ? "one" : ""}`} inert={stale} data-stale={stale || undefined}>
      <div>
        <h3>{weekends ? "Estimates for each weekend" : single && !loading ? `Leaving on each day, ${one ? "one way" : stay(prices[0]).toLowerCase()}` : weighs ? "Best value for each leaving day" : "Cheapest estimate for each leaving day"}</h3>
        <p className="mb-4 text-sm text-muted">{one ? "One-way" : "Round-trip"} estimates{only ? ` ${only}` : ""}, not prices to book. Airlines, times, bags and the exact price come with the full search.{estimates && !loading && ` Checked ${ago(estimates.at)}.`}</p>
        {!loading && <p className="-mt-2 mb-4 text-sm">Choosing {weekends ? "weekends" : "days"} here is free. Only loading the estimates used paid searches.</p>}
        <div ref={box} role="group" aria-label="Price estimates" aria-busy={loading}>{grid}</div>
        <div className="legend mt-4">
          <span><i className="low" />Within 10% of the cheapest</span><span><i className="high" />Most expensive</span><span>? No estimate</span><span>✓ Will be searched</span>
        </div>
        {!loading && weighs && <p className="hint"><span className="max-[760px]:hidden">“Off” is</span><span className="min-[761px]:hidden">Under each price:</span> days off work.{plan.after_work && ` Where there are two numbers, the lower one is for leaving after ${clock(plan.after_work)}.`} The full search counts them from the real flight times.</p>}
        {!loading && estimates!.failed > 0 && <p className="mt-2 text-sm font-medium">Some estimates couldn’t be checked. Those trips may still have flights.</p>}
      </div>
      <div>
        {lengths ? (
          <div className="mb-4">
            <h3>Leave {day(open)}, stay…</h3>
            <div className="mt-2 flex flex-wrap gap-1.5">
              {lengths.map((p) => <Pill key={tripKey(p)} on={chosen.has(tripKey(p))} onClick={() => onToggle(p)}>{stay(p)}, {p.price == null ? "no estimate" : money(p.price)}<small>home {day(p.ret!)}{weighs && p.days_off && `, ${offText(p.days_off)}`}</small></Pill>)}
            </div>
          </div>
        ) : !single && !weekends && !loading && <p className="mb-4 text-muted">Press a day to choose how long to stay.</p>}
        <div className="flex flex-wrap items-center justify-between gap-2"><h3>{one ? "Days" : "Trips"} to search and track</h3>{!loading && <span className="text-sm text-muted">{picks.length} of up to {plan.cap}</span>}</div>
        <p role="status" className="text-sm font-medium empty:hidden">{note}</p>
        {loading ? <p className="mt-2 text-muted" role="status">Getting estimates…</p> : picks.length ? (
          <ul className="picked">
            {picks.map((t) => { const as = pricedAs.get(tripKey(t)), price = as?.price; return (
              <li key={tripKey(t)}><span>{span(t)}<span className="block text-sm text-muted">{stay(t)}, {price == null ? "no estimate" : `about ${money(price)}`}{weighs && as?.days_off && `, ${offText(as.days_off)}`}</span></span>
                <Remove label={`Remove ${span(t)}`} onClick={() => onToggle({ ...t, price: price ?? null, days_off: as?.days_off ?? null })} /></li>
            ); })}
          </ul>
        ) : <p className="mt-2 font-medium">Pick at least one {one ? "day" : "trip"}.</p>}
        {!loading && <>
          <div className="mt-3">{picks.length > 0 && picks.every((t) => auto.includes(tripKey(t))) ? <span className="text-sm text-muted">We picked the {weighs ? "best value" : "cheapest"}. Add or remove any.</span> : <Button onClick={onCheapest}>Back to the {weighs ? "best value" : "cheapest"}</Button>}</div>
          <p className="hint">{runs}</p>
        </>}
      </div>
    </div>
  );
}
