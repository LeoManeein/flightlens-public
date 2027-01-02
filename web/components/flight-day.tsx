"use client";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Button } from "@/components/kit";
import { Days, daysFrom, isExact, plusDays } from "@/lib/flight-days";
import { day, monthDay, plural } from "@/lib/format";

const firstOf = (iso: string, months = 0) => { const d = new Date(`${iso.slice(0, 7)}-01T00:00:00Z`); d.setUTCMonth(d.getUTCMonth() + months); return d.toISOString().slice(0, 10); };
const KEYS: Record<string, number> = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 };
const DAYS = ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"];

/** When one flight leaves: a button with its day, and a calendar to pick one day, or two for a range. `onChange(null)` is any day
 *  that fits, offered only with `any`. `others`: days of the trip's other flights, marked in the calendar. */
export function FlightDay({ route, days, any = false, from, to, month, others, onChange }: {
  route: string; days: Days; any?: boolean; from: string; to?: string; month: string; others: string[]; onChange: (d: Days) => void;
}) {
  const [open, setOpen] = useState(false), box = useRef<HTMLSpanElement>(null), button = useRef<HTMLButtonElement>(null);
  const text = !days ? any ? "Any day that fits" : "Choose a day" : isExact(days) ? day(days[0]) : `${day(days[0])} to ${day(days[1])}`;
  const close = () => { setOpen(false); button.current?.focus({ preventScroll: true }); };
  useEffect(() => {
    if (!open) return;
    const outside = (e: PointerEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, [open]);
  return (
    <span ref={box} className="day-at" onKeyDown={(e) => { if (e.key === "Escape" && open) { e.preventDefault(); close(); } }}
      onBlur={(e) => { if (e.relatedTarget && !e.currentTarget.contains(e.relatedTarget)) setOpen(false); }}>
      <button ref={button} type="button" className="day-btn" aria-haspopup="dialog" aria-expanded={open} aria-label={`Day to fly from ${route}: ${text}`} onClick={() => setOpen(!open)}>
        <svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" strokeWidth={1.5} aria-hidden><rect x="2" y="3" width="12" height="11" rx="1.5" /><path d="M2 6.5h12M5 1.5V4M11 1.5V4" /></svg>
        {text}
      </button>
      {open && <Calendar {...{ route, days, any, from, to, month, others, onChange }} onClose={close} />}
    </span>
  );
}

function Calendar({ route, days, any, from, to, month, others, onChange, onClose }: Omit<Parameters<typeof FlightDay>[0], "any"> & { any: boolean; onClose: () => void }) {
  const fits = (d: string) => d >= from && (!to || d <= to);
  const start = days && fits(days[0]) ? days[0] : month > from ? month : from;
  const [at, setAt] = useState(start);  // the day the keyboard is on. Its month is the one shown
  const [fresh, setFresh] = useState(true);  // the next day picked starts over, instead of ending a range
  const box = useRef<HTMLDivElement>(null), follow = useRef(true);  // whether the focus goes along to that day
  useLayoutEffect(() => {
    if (follow.current) box.current?.querySelector<HTMLElement>('.cal-day[tabindex="0"]')?.focus({ preventScroll: true });
    follow.current = false;
  }, [at]);
  useEffect(() => { box.current?.scrollIntoView({ block: "nearest" }); }, []);

  const first = firstOf(at), next = firstOf(at, 1), shown = Array.from({ length: daysFrom(first, next) }, (_, n) => plusDays(first, n));
  const inMonth = (d: string) => (d < from ? from : to && d > to ? to : d);
  const turn = (n: number) => setAt(firstOf(at, n));
  const stop = fits(at) ? at : shown.find(fits);
  const pick = (d: string) => {
    const done = !fresh && isExact(days);  // the second day of a range
    onChange(done ? d < days![0] ? [d, days![0]] : [days![0], d] : [d, d]);
    setFresh(done);
    setAt(d);
  };
  const move = (e: React.KeyboardEvent, d: string) => {
    const to = e.key === "PageDown" || e.key === "PageUp" ? plusDays(firstOf(d, e.key === "PageDown" ? 1 : -1), Number(d.slice(8)) - 1) : KEYS[e.key] && plusDays(d, KEYS[e.key]);
    if (!to) return;
    e.preventDefault();
    follow.current = true;
    setAt(inMonth(to));
  };
  return (
    <div ref={box} className="cal" role="dialog" aria-label={`Days to fly from ${route}`}>
      <p className="font-medium">{route}</p>
      <p className="text-muted">Pick one day, or two for a range.{others.length > 0 && " ○ marks your other flights."}</p>
      <div className="cal-top">
        <button type="button" aria-label="Month before" disabled={first <= from} onClick={() => turn(-1)}>‹</button>
        <span className="font-medium" aria-live="polite">{new Date(`${first}T12:00:00`).toLocaleDateString("en-US", { month: "long", year: "numeric" })}</span>
        <button type="button" aria-label="Month after" disabled={!!to && next > to} onClick={() => turn(1)}>›</button>
      </div>
      <div className="cal-days">
        {DAYS.map((d) => <span key={d} aria-hidden>{d}</span>)}
        {shown.map((d, n) => {
          const on = !!days && d >= days[0] && d <= days[1], other = others.includes(d);
          const look = !on ? "" : isExact(days) ? "end" : d === days![0] ? "end from" : d === days![1] ? "end to" : "within";
          return <button key={d} type="button" className={`cal-day ${look} ${other ? "other" : ""}`} style={n ? undefined : { gridColumnStart: new Date(`${d}T00:00:00Z`).getUTCDay() + 1 }}
            disabled={!fits(d)} tabIndex={d === stop ? 0 : -1} aria-pressed={on} aria-label={`${day(d)}${other ? ", another flight of this trip" : ""}`} onClick={() => pick(d)} onKeyDown={(e) => move(e, d)}>{n + 1}</button>;
        })}
      </div>
      <div className="cal-foot">
        <span aria-live="polite">{!days ? any ? "Any day that fits" : "No day yet" : isExact(days) ? `Exactly ${monthDay(days[0])}` : `${plural(daysFrom(...days) + 1, "day")}, cheapest wins`}</span>
        <span className="flex items-center gap-3">
          {any && days && <button type="button" className="link" onClick={() => { onChange(null); setFresh(true); }}>Any day</button>}
          <Button kind="ink" className="!px-3 !py-1.5" onClick={onClose}>Done</Button>
        </span>
      </div>
    </div>
  );
}
