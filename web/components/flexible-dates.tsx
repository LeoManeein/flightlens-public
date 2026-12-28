"use client";
import { useState } from "react";
import { Changed } from "@/components/changed";
import { Check } from "@/components/form-controls";
import { Button, Choices, Field, Pill } from "@/components/kit";
import { FlexDates, FlexPlan, Trip } from "@/lib/api";
import { clock, day, list, monthDay, plural } from "@/lib/format";
import { WEEKDAYS } from "@/lib/search-times";
import { flexOf, monthName, nightsText, same } from "@/lib/trip-fields";

const cap = (s: string) => s[0].toUpperCase() + s.slice(1);
const DAYS = WEEKDAYS.map((d) => d.id);
type Shape = Trip["dates"]["patterns"][number];
const SHAPES: Shape[] = [["fri", "sun"], ["thu", "sun"], ["fri", "mon"], ["thu", "mon"], ["sat", "mon"]].map(([d, r]) => ({ depart: d, return: r }));
const away = (s: Shape) => ((DAYS.indexOf(s.return) - DAYS.indexOf(s.depart) + 7) % 7 || 7) + 1;
const LENGTHS: [string, [number, number]][] = [["1 week", [7, 7]], ["2 weeks", [14, 14]], ["1 month", [28, 31]], ["2 months", [55, 65]]];
const MOST_MONTHS = 6, MOST_NIGHTS = 90;
const AROUND: [number, number] = [4, 9];  // from a long weekend to a week with the weekends on both sides

/** This month and the eleven after it. */
function nextMonths(): string[] {
  const now = new Date();
  return Array.from({ length: 12 }, (_, i) => { const d = new Date(now.getFullYear(), now.getMonth() + i, 1); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`; });
}

/** How long, and when someone could leave. */
export function FlexibleDates({ dates, plan, holidays, onChange, onWeekends }: {
  dates: Trip["dates"]; plan: FlexPlan | null; holidays: React.ReactNode; onChange: (patch: Partial<Trip["dates"]>) => void;
  onWeekends: () => void;  // from a length of stay back to weekends
}) {
  const flex = flexOf({ dates } as Trip), { nights, months } = flex, one = flex.one_way, weekends = !one && !nights;
  const preset = LENGTHS.find(([, n]) => same(n, nights));
  const [custom, setCustom] = useState(false), [exact, setExact] = useState(false), [certain, setCertain] = useState(false);
  const other = !!nights && (custom || !preset);
  const range = !months.length && (exact || !!(dates.start || dates.end));
  const days = certain || flex.leave_on.length > 0 || flex.home_on.length > 0;
  const set = (patch: Partial<FlexDates>, more: Partial<Trip["dates"]> = {}) => onChange({ ...more, flex: { ...flex, ...patch } });
  const stay = (n: [number, number]) => set({ nights: n, ...(n[0] === n[1] && { home_on: [] }) });
  const least = (n: number) => stay([n, n > nights![1] ? Math.min(MOST_NIGHTS, Math.round(n * 1.5)) : nights![1]]);
  const most = (n: number) => stay([Math.min(n, nights![0]), n]);
  const strip = nextMonths(), full = months.filter((m) => strip.includes(m)).length >= MOST_MONTHS;
  const offered = plan?.holidays ?? [], near = flex.around ? offered.find((h) => h.date === flex.around)?.name : null;
  const around = (d: string | null) => { setExact(false); set({ around: d, months: [], ...(d && !nights && { nights: AROUND }) }, { start: null, end: null }); };
  const skipped = (plan?.weeks ?? []).filter((w) => !w.on).map((w) => w.week), every = plan?.weeks ?? [];
  return (
    <>
      {!one && (
        <Changed field="dates.flex.nights">
          <Choices label="How long?">
            <Pill on={weekends} onClick={() => { setCustom(false); onWeekends(); }}>Weekend</Pill>
            {LENGTHS.map(([name, n]) => <Pill key={name} on={!other && preset?.[0] === name} onClick={() => { setCustom(false); stay(n); }}>{name}<small>{nightsText(n)}</small></Pill>)}
            <Pill on={other} onClick={() => { setCustom(true); if (!nights) stay([10, 14]); }}>Other length<small>1 to {MOST_NIGHTS} nights</small></Pill>
          </Choices>
          {!other && nights && (
            <p className="hint"><button type="button" className="link" onClick={() => setCustom(true)}>Change the fewest and most nights</button></p>
          )}
          {other && nights && (
            <div className="stay mt-3">
              <Stepper label="Stay at least" value={nights[0]} onChange={least} />
              <Stepper label="At most" value={nights[1]} onChange={most} />
            </div>
          )}
        </Changed>
      )}
      {weekends && <Changed field="dates.patterns"><Shapes value={dates.patterns} onChange={(patterns) => onChange({ patterns })} /></Changed>}
      {flex.around ? (
        <Changed field="dates.flex.around">
          <div className="flex items-baseline justify-between gap-3"><span className="label">When could you leave?</span>
            <button type="button" className="link text-sm" onClick={() => around(null)}>Choose months</button></div>
          <HolidayPick holidays={offered} value={flex.around} onChange={around} />
          <p className="hint">{plan?.leaves_on_holiday ? "Trips that leave by" : "Trips that are away on"} {near ? `${near}, ${day(flex.around)},` : day(flex.around)} {plan?.leaves_on_holiday ? "and come home after it" : "or fly home that day"}.{plan?.after_work && ` Leaving after ${clock(plan.after_work)} takes no day off for the day you leave.`}</p>
        </Changed>
      ) : range ? (
        <div role="group" aria-label="Leave any time between">
          <div className="flex items-baseline justify-between gap-3"><span className="label">Leave any time between</span>
            <button type="button" className="link text-sm" onClick={() => { setExact(false); onChange({ start: null, end: null }); }}>Choose months</button></div>
          <div className="grid grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)] items-center gap-x-2.5 gap-y-1 max-[350px]:grid-cols-1">
            <Changed field="dates.start"><input type="date" aria-label="Leave no earlier than" className="input min-w-0" value={dates.start ?? ""} onChange={(e) => onChange({ start: e.target.value || null })} /></Changed>
            <span>and</span>
            <Changed field="dates.end"><input type="date" aria-label="Leave no later than" className="input min-w-0" value={dates.end ?? ""} onChange={(e) => onChange({ end: e.target.value || null })} /></Changed>
          </div>
        </div>
      ) : (
        <Changed field="dates.flex.months">
          <div className="flex items-baseline justify-between gap-3"><span className="label">When could you leave?</span>
            <button type="button" className="link text-sm" onClick={() => { setExact(true); set({ months: [] }); }}>Use exact dates</button></div>
          <div className="monthstrip" role="group" aria-label="Months you could leave in">
            {strip.map((m) => { const on = months.includes(m); return (
              <button key={m} type="button" aria-pressed={on} aria-label={monthName(m)} title={monthName(m)} disabled={!on && full}
                onClick={() => set({ months: (on ? months.filter((x) => x !== m) : [...months, m]).filter((x) => strip.includes(x)).sort() }, { start: null, end: null })}>
                {new Date(`${m}-01T12:00:00`).toLocaleDateString("en-US", { month: "short" })}</button>
            ); })}
          </div>
          {full && <p className="hint">Up to {MOST_MONTHS} months.</p>}
          {!one && offered.length > 0 && <div className="mt-2.5"><HolidayPick holidays={offered} value="" onChange={around} /></div>}
        </Changed>
      )}
      {weekends && every.length > 0 && (
        <Changed field="dates.flex.skip_weeks"><div role="group" aria-label="Which weekends?">
          <div className="flex items-baseline justify-between gap-3"><span className="label">Which weekends?</span>
            <button type="button" className="link text-sm" onClick={() => set({ skip_weeks: skipped.length < every.length ? every.map((w) => w.week) : [] })}>{skipped.length < every.length ? "Clear all" : "Select all"}</button></div>
          <div className="weekends">
            {every.map((w) => (
              <Pill key={w.week} on={!flex.skip_weeks.includes(w.week)} onClick={() => set({ skip_weeks: flex.skip_weeks.includes(w.week) ? flex.skip_weeks.filter((x) => x !== w.week) : [...flex.skip_weeks, w.week].sort() })}>
                {monthDay(w.first)} to {w.first.slice(0, 7) === w.last.slice(0, 7) ? Number(w.last.slice(8)) : monthDay(w.last)}{w.holiday && <small>{w.holiday === "Day off" ? "Your day off" : w.holiday}</small>}
              </Pill>
            ))}
          </div>
        </div></Changed>
      )}
      {weekends ? holidays : (
        <div className="grid gap-3.5">
          <Check checked={days} onChange={(on) => { setCertain(on); if (!on) set({ leave_on: [], home_on: [] }); }}>Only certain days of the week</Check>
          {days && <>
            <Changed field="dates.flex.leave_on"><DayPick label="Leave on" value={flex.leave_on} onChange={(leave_on) => set({ leave_on })} /></Changed>
            {!one && nights && (nights[0] === nights[1]
              ? <p className="hint !mt-0">Staying {plural(nights[0], "night")} {flex.leave_on.length ? `brings you home on ${list(flex.leave_on.map((d) => cap(DAYS[(DAYS.indexOf(d) + nights[0]) % 7])))}` : "sets the day you come home"}.</p>
              : <Changed field="dates.flex.home_on"><DayPick label="Come home on" value={flex.home_on} onChange={(home_on) => set({ home_on })} /></Changed>)}
          </>}
        </div>
      )}
    </>
  );
}

/** Holidays that fall on a workday, so a trip around one takes a day off less. */
function HolidayPick({ holidays, value, onChange }: { holidays: FlexPlan["holidays"]; value: string; onChange: (date: string | null) => void }) {
  return (
    <span className="picker holiday"><select className="select" aria-label="Around a holiday" value={value} onChange={(e) => e.target.value && onChange(e.target.value)}>
      {!value && <option value="">Or make the most of a holiday…</option>}
      {value && !holidays.some((h) => h.date === value) && <option value={value}>{day(value)}</option>}
      {holidays.map((h) => <option key={h.date} value={h.date}>{h.name === "Day off" ? "Your day off" : h.name}, {day(h.date)}</option>)}
    </select></span>
  );
}

function Stepper({ label, value, onChange }: { label: string; value: number; onChange: (n: number) => void }) {
  const [draft, setDraft] = useState<string | null>(null);  // while typing, so "30" can start with a 3
  const put = (n: number) => { setDraft(null); if (Number.isInteger(n) && n >= 1 && n <= MOST_NIGHTS && n !== value) onChange(n); };
  return (
    <div role="group" aria-label={label}>
      <span className="label">{label}</span>
      <span className="stepper">
        <button type="button" aria-label={`${label}: one night fewer`} disabled={value <= 1} onClick={() => put(value - 1)}>−</button>
        <input type="number" min={1} max={MOST_NIGHTS} aria-label={`${label}, in nights`} value={draft ?? value} onChange={(e) => setDraft(e.target.value)}
          onBlur={() => draft != null && put(Number(draft))} onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); put(Number(draft ?? value)); } }} />
        <button type="button" aria-label={`${label}: one night more`} disabled={value >= MOST_NIGHTS} onClick={() => put(value + 1)}>+</button>
      </span>{" "}
      <span className="text-sm text-muted">nights</span>
    </div>
  );
}

function DayPick({ label, value, onChange }: { label: string; value: string[]; onChange: (v: string[]) => void }) {
  return (
    <div role="group" aria-label={label}>
      <span className="label">{label}</span>
      <div className="daypick">
        <Pill on={!value.length} onClick={() => onChange([])}>Any</Pill>
        {WEEKDAYS.map(({ id, name }) => <Pill key={id} aria-label={name} on={value.includes(id)} onClick={() => onChange(value.includes(id) ? value.filter((d) => d !== id) : DAYS.filter((d) => d === id || value.includes(d)))}>{name.slice(0, 3)}</Pill>)}
      </div>
    </div>
  );
}

/** Which weekdays to leave and return on: common ones as buttons, any other pair behind "Other days". */
function Shapes({ value, onChange }: { value: Shape[]; onChange: (v: Shape[]) => void }) {
  const [other, setOther] = useState<Shape | null>(null);
  const is = (a: Shape) => (b: Shape) => a.depart === b.depart && a.return === b.return;
  const add = (p: Shape) => { if (!value.some(is(p))) onChange([...value, p]); };
  const days = (key: keyof Shape, label: string) => other && (
    <Field label={label}>
      <span className="picker block"><select className="input" value={other[key]} onChange={(e) => setOther({ ...other, [key]: e.target.value })}>
        {DAYS.map((d) => <option key={d} value={d}>{cap(d)}</option>)}
      </select></span>
    </Field>
  );
  return (
    <div className="space-y-2.5">
      <Choices label="Days away, pick any">
        {[...SHAPES, ...value.filter((p) => !SHAPES.some(is(p)))].map((p) => {
          const on = value.some(is(p));
          return <Pill key={p.depart + p.return} on={on} onClick={() => (on ? onChange(value.filter((x) => !is(p)(x))) : add(p))}>{cap(p.depart)} to {cap(p.return)}<small>{away(p)} days</small></Pill>;
        })}
        <Pill on={!!other} onClick={() => setOther(other ? null : { depart: "wed", return: "sun" })}>Other days</Pill>
      </Choices>
      {other && (
        <div className="flex items-end gap-2">
          {days("depart", "Leave on")}{days("return", "Come home on")}
          <Button onClick={() => { add(other); setOther(null); }}>Add</Button>
        </div>
      )}
    </div>
  );
}
