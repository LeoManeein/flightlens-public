"use client";
import { useState } from "react";
import { CHECK_TEXT } from "@/components/flights";
import { Button } from "@/components/kit";
import { Beat, Results, Trip, WatchStatus } from "@/lib/api";
import { airlineName } from "@/lib/airlines";
import { ago, day, list, money, plural } from "@/lib/format";
import { range, watchText } from "@/lib/trips";

/** Starts or stops watching. It sits beside the price of what it watches, on every kind of trip. */
export function WatchButton({ what, on = false, instead = false, className = "", ...props }: { what: "these flights" | "this flight" | "this plan"; on?: boolean; instead?: boolean } & Omit<React.ComponentProps<"button">, "children">) {
  return <Button {...props} className={className} aria-pressed={on}>{on ? "Stop watching" : `Watch ${what}${instead ? " instead" : ""}`}</Button>;
}

/** The box at the top of a trip that says what is watched. Each thing watched is one `WatchedItem`. */
export function WatchBox({ label, about, children }: { label: string; about?: string | null; children: React.ReactNode }) {
  return <section className="watching" aria-label={label}>{children}{about && <p className="text-sm text-muted">{about}</p>}</section>;
}

export function WatchedItem({ title, children, onShow, onStop, busy, name }: { title: React.ReactNode; children: React.ReactNode; onShow?: () => void; onStop: () => void; busy?: boolean; name?: string }) {
  return (
    <div className="watched-item">
      <div className="min-w-0 flex-[1_1_320px]"><p>{title}</p>{children}</div>
      <div className="flex flex-wrap gap-2">
        {onShow && <Button onClick={onShow} aria-label={name && `Show its flights, ${name}`}>Show its flights</Button>}
        <Button disabled={busy} onClick={onStop} aria-label={name && `Stop watching, ${name}`}>Stop watching</Button>
      </div>
    </div>
  );
}

const SHOWN = 2;

/** The exact flights someone watches on a round trip or a one-way trip, whichever dates the page shows. */
export function WatchedFlights({ watched, trip, beat, shown, canShow, onShow, onStop }: {
  watched: Results["watched"]; trip: Trip; beat: Beat | null; shown: (w: WatchStatus) => boolean; canShow: (w: WatchStatus) => boolean; onShow: (w: WatchStatus) => void; onStop: (index: number) => void;
}) {
  const [all, setAll] = useState(false);
  if (!watched.length) return null;
  return (
    <WatchBox label="The flights you watch" about={watchText(trip)}>
      {(all ? watched : watched.slice(0, SHOWN)).map((w, i) => {
        const check = w.latest_check, price = check?.verified_price, before = w.history.length > 1 ? w.history[w.history.length - 2].price : null;
        const moved = price != null && before != null ? Math.round(price) - Math.round(before) : 0;
        const gap = price != null && beat && !(beat.source === "airline_direct" && beat.price === price) ? Math.round(price - beat.price) : null;
        const when = w.ret_date ? range({ depart: w.out_date, ret: w.ret_date }) : day(w.out_date);
        const airlines = list([...new Set([...w.out_flights, ...w.ret_flights].map((f) => airlineName(f.slice(0, 2))))]), here = shown(w);
        return (
          <WatchedItem key={w.flights + w.out_date + w.ret_date} name={`${when}, ${w.flights}`} onShow={!here && canShow(w) ? () => onShow(w) : undefined} onStop={() => onStop(i)}
            title={<><b className="font-medium">{here ? `You’re watching ${w.ret_date ? "these flights" : "this flight"}` : "You’re watching"}</b>{(!here || watched.length > 1) && `: ${when}, ${airlines}`}</>}>
            <p className="text-sm">
              {price != null ? `${money(price)}, confirmed by the airline ${ago(check!.checked_at)}` : check ? `${CHECK_TEXT[check.status] ?? "Seller not confirmed"}, ${ago(check.checked_at)}` : "Not confirmed by the airline yet"}
              {moved !== 0 && `. ${moved < 0 ? "Down" : "Up"} ${money(Math.abs(moved))} since the check before`}
              {gap != null && `. ${gap === 0 ? "The same as" : gap < 0 ? `${money(-gap)} under` : `${money(gap)} above`} the price to beat`}
              {". "}{w.in_latest_search ? `The latest search shows ${money(w.search_price)}` : "Not in the latest search"}.
            </p>
          </WatchedItem>
        );
      })}
      {watched.length > SHOWN && <button type="button" className="link text-sm" aria-expanded={all} onClick={() => setAll(!all)}>{all ? "Show fewer" : `Show all ${plural(watched.length, "watched choice")}`}</button>}
    </WatchBox>
  );
}
