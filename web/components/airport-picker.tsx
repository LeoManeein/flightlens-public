"use client";
import { useEffect, useId, useRef, useState } from "react";
import { Pill } from "@/components/kit";
import { api } from "@/lib/api";
import { City, cityOf, codesOf, findAirports, Match, titleOf } from "@/lib/airports";

let loaded: Promise<City[]> | null = null;
const loadCities = () => (loaded ??= api<City[]>("/api/airports").catch((e) => { loaded = null; throw e; }));

/** Every city with its airports. Empty until it has loaded. */
export function useCities(): City[] {
  const [cities, setCities] = useState<City[]>([]);
  useEffect(() => { loadCities().then(setCities).catch(() => {}); }, []);
  return cities;
}

/** One side of a trip: type a city or an airport, then leave out any airports you don't want. `value` is "JFK,LGA,EWR".
 *  `small`: one stop in a list of them, where the airports show only if the city has several. */
export function AirportPicker({ label, value, small = false, onChange }: { label: string; value: string; small?: boolean; onChange: (value: string) => void }) {
  const cities = useCities();
  const [typed, setTyped] = useState<string | null>(null);  // null: not searching
  const [adding, setAdding] = useState(false);
  const [at, setAt] = useState(0);
  // Airports left out stay in view, until the value is changed from outside (the assistant, the swap button).
  const [shown, setShown] = useState<string[]>([]);
  const [mine, setMine] = useState(value);
  if (value !== mine) { setMine(value); setShown([]); }
  const id = useId(), input = useRef<HTMLInputElement>(null), cancelled = useRef(false);

  const on = codesOf(value);
  const all = [...new Set([...shown, ...on.flatMap((c) => [c, ...(cityOf(cities, c)?.airports.map((a) => a.code) ?? [])])])];
  const pills = [...new Set([...all.map((c) => cityOf(cities, c)).filter((c) => c !== undefined)])].flatMap((c) => c.airports)
    .filter((a) => all.includes(a.code)).concat(all.filter((c) => !cityOf(cities, c)).map((code) => ({ code, name: "" })));
  const open = typed !== null, found = open ? findAirports(cities, typed) : [];
  const put = (codes: string[], keep: string[]) => { const next = codes.join(","); setMine(next); setShown(keep); onChange(next); };
  const close = () => { setTyped(null); setAdding(false); setAt(0); };
  const take = (m: Match) => { put(adding ? [...new Set([...on, ...m.codes])] : m.codes, adding ? all : []); close(); };
  const pick = (m: Match) => { take(m); cancelled.current = true; input.current?.blur(); };
  /** Leaving the field keeps a code or city typed in full, unless a choice was just made or Escape was pressed. */
  const leave = () => {
    if (!cancelled.current && found[0]?.exact) take(found[0]); else close();
    cancelled.current = false;
  };
  const title = small && on.length === 1 ? cityOf(cities, on[0])?.name ?? on[0] : titleOf(cities, on);
  return (
    <div className={`picker-side ${small ? "small" : ""}`}>
      <label className={small ? "sr-only" : "label"} htmlFor={id}>{adding ? `${label}: add a city or airport` : label}</label>
      <div className="relative" onBlur={(e) => { if (!e.currentTarget.contains(e.relatedTarget)) leave(); }}>
        <input ref={input} id={id} role="combobox" aria-expanded={open} aria-controls={`${id}-list`} aria-autocomplete="list"
          aria-activedescendant={open && found[at] ? `${id}-${at}` : undefined}
          autoComplete="off" autoCorrect="off" spellCheck={false} placeholder="City or airport" title={open ? undefined : title}
          className={`airport ${(open ? typed : title).length > 9 || !(open ? typed : title) ? "long" : ""}`}
          value={open ? typed : title} onFocus={() => { cancelled.current = false; setTyped((t) => t ?? ""); }} onChange={(e) => { setTyped(e.target.value); setAt(0); }}
          onKeyDown={(e) => {
            if (e.key === "Escape") { cancelled.current = true; input.current?.blur(); }
            else if (e.key === "Enter") { e.preventDefault(); if (found[at]) pick(found[at]); }
            else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
              e.preventDefault();
              if (found.length) setAt((at + (e.key === "ArrowDown" ? 1 : found.length - 1)) % found.length);
            }
          }} />
        {open && (
          <div id={`${id}-list`} role="listbox" aria-label={label} className="airport-list" onMouseDown={(e) => e.preventDefault()}>
            {found.map((m, i) => (
              <div key={m.name + m.codes.join()} id={`${id}-${i}`} role="option" aria-selected={i === at} onMouseEnter={() => setAt(i)} onClick={() => pick(m)}>
                <span>{m.name}</span><span className="text-sm text-muted">{m.codes.join(", ")}</span>
              </div>
            ))}
            {!found.length && <p className="px-3.5 py-3 text-muted">{typed ? "No city or airport by that name. A 3-letter airport code works too." : "Type a city, like New York, or an airport code."}</p>}
          </div>
        )}
      </div>
      {pills.length > (small ? 1 : 0) && (
        <div role="group" aria-label={`Airports, ${label.toLowerCase()}`} className="mt-2.5 flex flex-wrap gap-2">
          {pills.map((a) => {
            const ticked = on.includes(a.code);
            return (
              <Pill key={a.code} on={ticked} className="airport-pill" onClick={() => put(pills.map((p) => p.code).filter((c) => (c === a.code ? !ticked : on.includes(c))), all)}>
                {ticked && <svg aria-hidden viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round"><path d="M2.5 8.5l3.5 3.5 7.5-8" /></svg>}
                <b className="font-semibold">{a.code}</b>{a.name && <span className="text-sm">{a.name}</span>}
              </Pill>
            );
          })}
          {!small && <button type="button" className="pill airport-pill text-muted" aria-label={`Add another city or airport, ${label.toLowerCase()}`} onClick={() => { setAdding(true); setTyped(""); input.current?.focus(); }}>
            <svg aria-hidden viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M8 3v10M3 8h10" /></svg>Add
          </button>}
        </div>
      )}
      {pills.length > 0 && !on.length && <p role="alert" className="mt-2 text-sm font-medium">Keep at least one airport.</p>}
    </div>
  );
}
