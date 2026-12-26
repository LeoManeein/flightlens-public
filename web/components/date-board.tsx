"use client";
import { useRef, useState } from "react";
import { Pill } from "@/components/kit";
import { Pair } from "@/lib/api";
import { day, money, monthDay, nights, weekday } from "@/lib/format";
import { notSearched } from "@/lib/jobs";
import { daysOff, PAIR_TEXT, pairKey, pairState, range } from "@/lib/trips";

/** Monday of the week a trip leaves in. */
function weekOf(iso: string): string {
  const d = new Date(`${iso}T12:00:00Z`);
  d.setUTCDate(d.getUTCDate() - ((d.getUTCDay() + 6) % 7));
  return d.toISOString().slice(0, 10);
}
const month = (iso: string) => iso.slice(0, 7);
const shapeOf = (p: Pair) => `${new Date(`${p.depart}T12:00:00Z`).getUTCDay()}-${nights(p)}`;

/** Leaving weeks across, trip shapes ("Fri to Sun") down. Null when the dates are too irregular to line up. */
function asGrid(pairs: Pair[]) {
  const weeks = [...new Set(pairs.map((p) => weekOf(p.depart)))].sort();
  const shapes = [...new Map([...pairs].sort((a, b) => a.depart.localeCompare(b.depart)).map((p) => [shapeOf(p), p]))]
    .sort(([, a], [, b]) => (new Date(b.depart).getUTCDay() - new Date(a.depart).getUTCDay()) || nights(a) - nights(b));
  if (weeks.length > 6 || weeks.length < 2 || pairs.length < weeks.length * shapes.length * 0.55) return null;
  const sameDay = new Set(pairs.map((p) => weekday(p.depart))).size === 1;
  const label = (p: Pair) => (sameDay ? `Back ${weekday(p.ret, "long")}` : `${weekday(p.depart)} to ${weekday(p.ret)}`);
  // 2 and 9 nights can both be "Fri to Sun". The plain list shows the dates instead.
  if (new Set(shapes.map(([, p]) => label(p))).size < shapes.length) return null;
  return {
    weeks: weeks.map((w) => ({ week: w, label: sameDay ? day(pairs.find((p) => weekOf(p.depart) === w)!.depart) : `Week of ${monthDay(w)}` })),
    shapes: shapes.map(([shape, p]) => ({ shape, label: label(p) })),
    at: (week: string, shape: string) => pairs.find((p) => weekOf(p.depart) === week && shapeOf(p) === shape),
  };
}

/** The dates to choose from. Moving across them (mouse, touch or arrow keys) updates the summary above. */
export function DateBoard({ pairs, current, top, never, onMove, onPick, hover }: {
  pairs: Pair[]; current: string; top: string | null; never: boolean; onMove: (key: string) => void; onPick: (key: string) => void; hover: boolean;
}) {
  const box = useRef<HTMLDivElement>(null);
  const months = [...new Set(pairs.map((p) => month(p.depart)))].sort();
  const byMonth = months.length > 1 && new Set(pairs.map((p) => weekOf(p.depart))).size > 6;
  const currentMonth = month(current.split("|")[0]);
  const [shown, setShown] = useState({ month: currentMonth, from: currentMonth });
  // Picking a date elsewhere on the page opens its month.
  if (shown.from !== currentMonth) setShown({ month: currentMonth, from: currentMonth });
  const open = months.includes(shown.month) ? shown.month : months[0];
  const visible = (byMonth ? pairs.filter((p) => month(p.depart) === open) : pairs).slice().sort((a, b) => a.depart.localeCompare(b.depart) || a.ret.localeCompare(b.ret));
  const grid = asGrid(visible);
  const focusable = visible.some((p) => pairKey(p) === current) ? current : visible[0] && pairKey(visible[0]);
  const years = new Set(months.map((m) => m.slice(0, 4))).size > 1;

  const move = (e: React.KeyboardEvent, from: HTMLElement) => {
    const dir = { ArrowRight: [1, 0], ArrowLeft: [-1, 0], ArrowDown: [0, 1], ArrowUp: [0, -1] }[e.key];
    if (!dir || !box.current) return;
    e.preventDefault();
    const a = from.getBoundingClientRect();
    let best: HTMLElement | null = null, least = Infinity;
    for (const el of box.current.querySelectorAll<HTMLElement>("[data-key]")) {
      const b = el.getBoundingClientRect(), x = b.left - a.left, y = b.top - a.top;
      const along = x * dir[0] + y * dir[1], across = Math.abs(x * dir[1]) + Math.abs(y * dir[0]);
      if (el !== from && along > 4 && along + across * 4 < least) { least = along + across * 4; best = el; }
    }
    best?.focus();
  };

  const cell = (p: Pair) => {
    const key = pairKey(p), state = never ? "new" : pairState(p);
    const note = state === "priced" ? daysOff(p.pick!.pto_days) : notSearched(p.errors) ? PAIR_TEXT.new : PAIR_TEXT[state];
    return (
      <button key={key} type="button" data-key={key} className={`cell ${key === top ? "top" : ""} ${state === "priced" ? "" : "unpriced"}`}
        aria-pressed={key === current} tabIndex={key === focusable ? 0 : -1}
        aria-label={`${range(p)}, ${state === "priced" ? `${money(p.pick!.price)}, ${note}${key === top ? ", first in this order" : ""}` : `${note}${state === "failed" ? ", price unknown" : ""}`}`}
        onPointerEnter={(e) => { if (hover && e.pointerType === "mouse") onMove(key); }}
        onFocus={() => onMove(key)} onClick={() => onPick(key)} onKeyDown={(e) => move(e, e.currentTarget)}>
        <span className={`cell-dates ${grid ? "" : "always"}`}>{monthDay(p.depart)} to {monthDay(p.ret)}</span>
        <span className="num">{state === "priced" ? money(p.pick!.price) : state === "failed" ? "?" : "–"}</span>
        <span className="cell-note">{note}</span>
      </button>
    );
  };

  return (
    <>
      {byMonth && (
        <div className="mb-3 flex flex-wrap gap-1.5" role="group" aria-label="Month">
          {months.map((m) => {
            const prices = pairs.filter((p) => month(p.depart) === m && p.pick).map((p) => p.pick!.price);
            return (
              <Pill key={m} on={m === open} onClick={() => {
                setShown({ month: m, from: currentMonth });
              }}>
                {new Date(`${m}-01T12:00:00`).toLocaleDateString("en-US", { month: "long", ...(years ? { year: "numeric" } : {}) })}
                {prices.length > 0 && <span className="opacity-75"> from {money(Math.min(...prices))}</span>}
              </Pill>
            );
          })}
        </div>
      )}
      <div ref={box} className={`board ${grid ? "" : "loose"}`} role="group" aria-label="Dates" style={{ "--cols": grid?.weeks.length } as React.CSSProperties}>
        {grid ? (
          <>
            <span className="board-head" />
            {grid.weeks.map((w) => <span key={w.week} className="board-head">{w.label}</span>)}
            {grid.shapes.map((s) => [
              <span key={s.shape} className="board-head side">{s.label}</span>,
              ...grid.weeks.map((w) => { const p = grid.at(w.week, s.shape); return p ? cell(p) : <span key={w.week + s.shape} className="board-gap" />; }),
            ])}
          </>
        ) : visible.map(cell)}
      </div>
    </>
  );
}
