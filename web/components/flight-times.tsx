"use client";
import { useState } from "react";
import { Changed } from "@/components/changed";
import { fullTime } from "@/components/form-controls";
import { Button, Field, Pill } from "@/components/kit";
import type { DatePreview } from "@/components/trip-dates";
import { LegPrefs, Trip, Window } from "@/lib/api";
import { clock, nights, plural, windowText } from "@/lib/format";

/** Hours into the day, or `blank` without a time. */
const hour = (t: string | null | undefined, blank: number) => (t ? Number(t.slice(0, 2)) + Number(t.slice(3, 5)) / 60 : blank);
const time = (h: number) => fullTime(`${String(Math.floor(h)).padStart(2, "0")}:${h % 1 ? "30" : "00"}`);
/** A side at midnight is no limit, so "any time" is stored as nothing. */
const startAt = (h: number) => (h <= 0 ? null : time(h)), endAt = (h: number) => (h >= 24 ? null : time(h));
const toWindow = (start: string | null, end: string | null): Window => (start || end ? { start, end } : null);
/** A time the slider can't show, because it moves in half hours. */
const between = (t: string | null | undefined) => !!t && !/^\d\d:[03]0(:00)?$/.test(t);
const at = (part: number) => `calc(10px + (100% - 20px) * ${part})`;  // a handle is 20px wide

const PARTS: [string, string, number, number][] = [["Any time", "", 0, 24], ["Morning", "before noon", 0, 12], ["Afternoon", "noon to 6 PM", 12, 18], ["Evening", "6 PM or later", 18, 24]];

type Kind = "depart_between" | "arrive_between";
const KINDS: [Kind, string][] = [["depart_between", "Leaves"], ["arrive_between", "Lands"]];
const other = (k: Kind): Kind => (k === "depart_between" ? "arrive_between" : "depart_between");

/** One flight, limited by when it leaves or when it lands. A trip saved with both keeps both until its times are changed here. */
export function FlightTime({ id, title, leg, onChange }: { id: string; title: string; leg: LegPrefs; onChange: (l: LegPrefs) => void }) {
  const [picked, setPicked] = useState<Kind>("depart_between");
  const [kept, setKept] = useState<Partial<Record<Kind, Window>>>({});  // what was set before switching, so switching back brings it back
  const [typing, setTyping] = useState(false);
  const both = !!leg.depart_between && !!leg.arrive_between;
  // What is set decides, so the assistant's answer shows on the right button.
  const kind: Kind = both ? picked : leg.arrive_between ? "arrive_between" : leg.depart_between ? "depart_between" : picked;
  const value = leg[kind], from = hour(value?.start, 0), to = hour(value?.end, 24);
  const start = value?.start ?? null, end = value?.end ?? null, exact = typing || between(start) || between(end);
  const put = (w: Window) => { setPicked(kind); onChange({ ...leg, [kind]: w, [other(kind)]: null }); };
  const choose = (k: Kind) => {
    if (k === kind) return;
    setPicked(k);
    if (both) return;  // only looks at the other limit
    setKept({ ...kept, [kind]: value });
    onChange({ ...leg, [kind]: null, [k]: kept[k] ?? null });
  };
  const verb = kind === "depart_between" ? "Leaves" : "Lands", none = !value;
  return (
    <Changed field={`${id}.depart_between`} className="min-w-0"><Changed field={`${id}.arrive_between`}>
      <div className="box times">
        <div className="mb-3.5 flex flex-wrap items-center justify-between gap-2">
          <h3>{title}</h3>
          <div className="flex gap-2" role="group" aria-label={`${title}: limit when it leaves or when it lands`}>
            {KINDS.map(([k, name]) => <Pill key={k} on={k === kind} onClick={() => choose(k)}>{name}</Pill>)}
          </div>
        </div>
        <p className="text-[17px] font-medium">{verb} {windowText(value)}</p>
        <p className="text-sm text-muted">
          {both ? `It also ${kind === "depart_between" ? "lands" : "leaves"} ${windowText(leg[other(kind)])}. Changing the time here removes that limit.`
            : none ? "No limit on when it leaves or lands." : kind === "depart_between" ? "It can land any time." : "It can leave any time."}
        </p>
        <div className="slider">
          <i /><i style={{ left: at(from / 24), width: `calc((100% - 20px) * ${Math.max(0, to - from) / 24})` }} />
          <input type="range" min={0} max={24} step={0.5} aria-label={`${title}: ${verb.toLowerCase()} no earlier than`} aria-valuetext={start ? clock(start) : "No limit"} value={from}
            onChange={(e) => put(toWindow(startAt(Math.min(Number(e.target.value), Math.max(0, to - 1))), end))} />
          <input type="range" min={0} max={24} step={0.5} aria-label={`${title}: ${verb.toLowerCase()} no later than`} aria-valuetext={end ? clock(end) : "No limit"} value={to}
            onChange={(e) => put(toWindow(start, endAt(Math.max(Number(e.target.value), Math.min(24, from + 1)))))} />
        </div>
        <div className="ticks" aria-hidden>{["12 AM", "6 AM", "Noon", "6 PM", "12 AM"].map((t, i) => <span key={i}>{t}</span>)}</div>
        <div className="even four" role="group" aria-label={`${title}: part of the day`}>
          {PARTS.map(([name, hours, a, b]) => <Pill key={name} title={hours || undefined} on={from === a && to === b} onClick={() => { setTyping(false); put(toWindow(startAt(a), endAt(b))); }}>{name}{hours && <span className="sr-only">, {hours}</span>}</Pill>)}
        </div>
        {exact ? (
          <div className="mt-3">
            <div className="grid grid-cols-2 gap-2">
              {([["No earlier than", start, (t) => toWindow(t, end)], ["No later than", end, (t) => toWindow(start, t)]] as [string, string | null, (t: string | null) => Window][]).map(([words, t, next]) => (
                <Field key={words} label={words}><input type="time" className="input min-w-0" value={t?.slice(0, 5) ?? ""} onChange={(e) => { setTyping(true); put(next(fullTime(e.target.value))); }} /></Field>
              ))}
            </div>
            <p className="hint">Leave a side blank for no limit.</p>
          </div>
        ) : <button type="button" className="link mt-3 text-sm" onClick={() => setTyping(true)}>Type exact times</button>}
        {to < from && <p className="mt-3 text-sm font-medium">{clock(value!.end!)} is before {clock(value!.start!)}, so no flight can match.</p>}
      </div>
    </Changed></Changed>
  );
}

const STAYS: [string, number][] = [["Any", 0], ["24 hours", 24], ["36 hours", 36], ["48 hours", 48]];

/** The shortest time between landing there and flying home. The line grows with the trip, always in whole days. */
export function TimeThere({ where, trip, preview, onChange }: { where: string; trip: Trip; preview: DatePreview; onChange: (hours: number | null) => void }) {
  const hours = trip.prefs.min_hours_at_destination ?? 0;
  const longest = Math.max(hours / 24, ...(preview.trips ?? preview.previous ?? []).map(nights));
  const step = Math.max(1, Math.ceil(longest / 4)), max = step * 96;  // four parts of `step` days
  return (
    <Changed field="prefs.min_hours_at_destination" className="mt-4">
      <div className="box times">
        <h3 className="mb-2.5">Time {where}</h3>
        <p className="text-[17px] font-medium">{hours ? `At least ${plural(hours, "hour")}` : "Any length of stay"}</p>
        <p className="text-sm text-muted">From landing there until your flight home leaves. Hours in the air don’t count.</p>
        <div className="slider">
          <i /><i style={{ left: at(hours / max), width: `calc((100% - 20px) * ${1 - hours / max} + 10px)` }} />
          <input type="range" min={0} max={max} step={1} aria-label={`Shortest time ${where}`} aria-valuetext={hours ? `At least ${plural(hours, "hour")}` : "Any length of stay"}
            value={hours} onChange={(e) => onChange(Number(e.target.value) || null)} />
        </div>
        <div className="ticks" aria-hidden><span>Landing</span>{[1, 2, 3, 4].map((n) => <span key={n}>{plural(n * step, "day")}</span>)}</div>
        <div className="even four max-w-[420px]" role="group" aria-label={`Shortest time ${where}`}>
          {STAYS.map(([name, h]) => <Pill key={name} on={hours === h} onClick={() => onChange(h || null)}>{name}</Pill>)}
        </div>
        <TightStay trip={trip} preview={preview} onFix={onChange} />
      </div>
    </Changed>
  );
}

const ROOM = 6;  // hours beyond the minimum stay below which the flight itself, and finding one, gets hard

/** The time rules can contradict each other and quietly rule everything out, so say so before a search does. */
function TightStay({ trip, preview, onFix }: { trip: Trip; preview: DatePreview; onFix: (hours: number) => void }) {
  const min = trip.prefs.min_hours_at_destination;
  if (!min || !preview.trips?.length) return null;
  const leave = trip.outbound.depart_between?.start, land = trip.outbound.arrive_between?.start, back = trip.return.depart_between?.end;
  const away = preview.trips.map((t) => nights(t) * 24 - Math.max(hour(leave, 0), hour(land, 0)) + hour(back, 24));
  const tight = away.filter((h) => h - min < ROOM + 0.01).length;
  if (!tight) return null;
  const shortest = Math.min(...away), fix = Math.floor((shortest - 2 * ROOM) / 4) * 4;
  const rules = [leave && `leaving ${clock(leave)} or later`, land && `landing ${clock(land)} or later`, back && `flying home by ${clock(back)}`].filter(Boolean).join(" and ");
  return (
    <div role="status" className="warn rise mt-4 flex flex-wrap items-center gap-x-3 gap-y-2 text-sm">
      <p className="min-w-0 flex-1 basis-64">
        <span className="font-medium">{plural(min, "hour")} may rule out {tight === away.length ? "every trip" : `${tight} of these ${away.length} trips`}.</span> The shortest gives
        you {Math.max(0, Math.round(shortest))} hours at most{rules && `, ${rules}`}, and the flight there comes out of that.
      </p>
      {fix > 0 && fix < min && <Button className="!py-1.5" onClick={() => onFix(fix)}>Use {fix} hours</Button>}
    </div>
  );
}
