"use client";
import { useEffect, useState } from "react";
import { BookLinks, CHECK_TEXT, OfferRow, Sellers, bagText } from "@/components/flights";
import { Airlines, Button, Field, Row } from "@/components/kit";
import { api, Beat, History, Offer, Results, SearchCost, Trip, Verification } from "@/lib/api";
import { ago, day, money, plural } from "@/lib/format";
import { notSearched, withCost } from "@/lib/jobs";
import { fareText, plainReason, range } from "@/lib/trips";

const spanText = (o: Offer) => { const [a, b] = o.itineraries; return b ? `${day(a.depart)} to ${day(b.depart)}` : day(a.depart); };

export function WatchedRow({ watched, about, beat, onStop }: { watched: Results["watched"]; about: string; beat: Beat | null; onStop: (index: number) => void }) {
  return (
    <Row title="Watched flights" value={watched.length || "None"}>
      {watched.map((w, i) => {
        const price = w.latest_check?.verified_price, old = (price != null ? w.history.slice(0, -1) : w.history).slice(-4).map((h) => money(h.price));
        const gap = price != null && beat && !(beat.source === "airline_direct" && beat.price === price) ? Math.round(price - beat.price) : null;
        return (
          <div key={i} className="offer-row">
            <span className="num">{price != null ? money(price) : "–"}</span>
            <div className="min-w-0">
              <p><Airlines codes={[...w.out_flights, ...w.ret_flights].map((f) => f.slice(0, 2))} />, {w.ret_date ? `${day(w.out_date)} to ${day(w.ret_date)}` : day(w.out_date)}</p>
              <p className="text-sm text-muted">{w.flights}</p>
              <p className="text-sm text-muted">
                {!w.latest_check ? "Not confirmed yet" : price != null ? `Airline price confirmed ${ago(w.latest_check.checked_at)}` : `${CHECK_TEXT[w.latest_check.status] ?? "Seller not confirmed"}, ${ago(w.latest_check.checked_at)}`}
                {old.length > 0 && `. Before that ${old.join(", ")}`}
                {gap != null && `. ${gap === 0 ? "The same as" : gap < 0 ? `${money(-gap)} under` : `${money(gap)} above`} the price to beat`}
                {". "}{w.in_latest_search ? `The latest search shows ${money(w.search_price)}` : "Not in the latest search"}.
              </p>
            </div>
            <button type="button" className="link text-sm" onClick={() => onStop(i)}>Stop watching</button>
          </div>
        );
      })}
      <p className="mt-2.5 text-sm text-muted">{!watched.length && "Open the flights for a date and choose “Watch these flights”. "}{about}</p>
    </Row>
  );
}

export function QuotesRow({ trip, one, quotes, beat, onSaved }: { trip: string; one: boolean; quotes: History["quotes"]; beat: Beat | null; onSaved: () => void }) {
  const [form, setForm] = useState({ depart: "", ret: "", price: "", seller: "", note: "", flights: "" });
  const [message, setMessage] = useState<string | null>(null);
  useEffect(() => {
    api<{ defaults: { quote_seller: string | null } }>("/api/settings/defaults")
      .then((r) => setForm((f) => ({ ...f, seller: f.seller || r.defaults.quote_seller || "" }))).catch(() => {});
  }, []);
  const path = `/api/trips/${encodeURIComponent(trip)}/quotes`;
  const set = (change: Partial<typeof form>) => { setForm({ ...form, ...change }); setMessage(null); };
  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await api(path, { method: "POST", body: JSON.stringify({ ...form, ret: one ? form.depart : form.ret, price: Number(form.price) }) });
      setForm({ ...form, price: "", note: "", flights: "" });
      setMessage("Added.");
      onSaved();
    } catch { setMessage("That didn’t save. Check the dates and price, then try again."); }
  };
  const remove = async (id: number) => {
    try { await api(`${path}/${id}`, { method: "DELETE" }); onSaved(); } catch { setMessage("That didn’t delete. Try again."); }
  };
  return (
    <Row title="Prices you saw yourself" value={quotes.length ? `${quotes.length}, lowest ${money(Math.min(...quotes.map((x) => x.price)))}` : "None"}>
      {quotes.map((x) => (
        <div key={x.id} className="offer-row">
          <span className="num">{money(x.price)}</span>
          <div className="min-w-0">
            <p>{x.seller}</p>
            <p className="text-sm text-muted">{range(x)}. You added this {ago(x.created_at)}{x.flights && `. ${x.flights}`}{x.note && `. ${x.note}`}</p>
          </div>
          <button type="button" className="link text-sm" onClick={() => remove(x.id)}>Delete</button>
        </div>
      ))}
      {beat && (
        <p className="mt-2.5 text-sm text-muted">
          The price to beat is <b className="text-ink">{money(beat.price)}</b> from {beat.seller}, {range(beat)}, {beat.source === "user_reported" ? "which you saw" : "confirmed"} {ago(beat.at)}.
          It’s the lowest of these and the airline prices from the last 2 days, and alerts compare against it. Delete a price once you can’t book it any more.
        </p>
      )}
      <form className="quote-form" onSubmit={save}>
        <Field label="Leave"><input className="input" type="date" required value={form.depart} onChange={(e) => set({ depart: e.target.value })} /></Field>
        {!one && <Field label="Return"><input className="input" type="date" required min={form.depart} value={form.ret} onChange={(e) => set({ ret: e.target.value })} /></Field>}
        <Field label="Price in dollars"><input className="input" type="number" min="1" step="any" required value={form.price} onChange={(e) => set({ price: e.target.value })} /></Field>
        <Field label="Seller"><input className="input" required value={form.seller} onChange={(e) => set({ seller: e.target.value })} /></Field>
        <Field label="Flights, optional"><input className="input" placeholder="WS100 WS200 / AC300" value={form.flights} onChange={(e) => set({ flights: e.target.value.toUpperCase() })} /></Field>
        <Field label="Note, optional"><input className="input" value={form.note} onChange={(e) => set({ note: e.target.value })} /></Field>
        <Button type="submit" className="justify-self-start">Add this price</Button>
      </form>
      <p className="text-sm" role="status">{message}</p>
    </Row>
  );
}

export function OneWayRow({ trip, res, busy, cost, onRetry }: { trip: Trip; res: Results; busy: boolean; cost: SearchCost | null | undefined; onRetry: () => void }) {
  const today = new Date().toLocaleDateString("en-CA");
  const total = [...trip.outbound_dates, ...trip.inbound_dates].filter((d) => d >= today).length;
  if (!total) return null;
  const rows = [...res.outbound_only, ...res.inbound_only];
  const low = Math.min(...rows.flatMap((r) => r.options.flatMap((o) => o.fit_price ?? [])));
  const missed = rows.filter((r) => r.status === "source_error").length;
  const value = !rows.length ? `${plural(total, "date")}, not searched` : Number.isFinite(low) ? `${plural(rows.length, "date")}, from ${money(low)}${missed ? `, ${missed} not checked` : ""}`
    : missed ? "Couldn’t check. Price unknown" : rows.some((r) => r.options.length) ? "No carry-on fare" : rows.every((r) => r.status === "no_results") ? "No flights listed" : "Nothing fits your rules";
  const side = (title: string, results: Results["outbound_only"]) => results.map((r) => (
    <div key={title + r.depart} className="mt-4 first:mt-0">
      <h3>{title}, {day(r.depart)}</h3>
      {r.status === "source_error" ? (
        <div className="mt-1.5">
          <p>{notSearched([r.error ?? ""]) ? "Not searched, to stay within this trip’s limit of paid searches." : "Couldn’t check, price unknown. There may be flights."} <button type="button" className="link" disabled={busy || cost === undefined} onClick={onRetry}>{busy ? "Searching…" : withCost("Try again", cost)}</button></p>
          {r.error && <details className="tech"><summary>Technical details</summary><code>{r.error}</code></details>}
        </div>
      ) : r.options.length ? r.options.map((o) => <OfferRow key={o.key + o.ticketing} offer={o} />) : <p className="text-muted">No flights fit your rules.</p>}
    </div>
  ));
  return (
    <Row title="One-way flights" value={value} open={!res.pairs.length && rows.length > 0 || undefined}>
      {rows.length ? <>{side("Going", res.outbound_only)}{side("Coming back", res.inbound_only)}</> : <p className="text-muted">Search to see one-way prices for these dates.</p>}
    </Row>
  );
}

function checkNote(v: Verification): string {
  if (v.verified_price == null) return CHECK_TEXT[v.status] ?? "Seller not confirmed";
  if (v.rule_reasons.length) return `Doesn’t fit your rules now: ${v.rule_reasons.map(plainReason).join(", ")}`;
  if (v.outdated) return `Probably out of date. The lowest fare for these flights is ${money(v.now_search_price)} now`;
  if (v.now_search_price == null) return "Not in the latest search, so it may be gone";
  return `Airline price confirmed: ${fareText(v.fares ?? v.sellers ?? "")}. ${bagText(v.carry_on)}`;
}

export function ChecksRow({ checks, about, watching, onWatch }: { checks: Verification[]; about: string; watching: (o: Offer) => boolean; onWatch: (o: Offer) => void }) {
  const old = (v: Verification) => Number(v.outdated || v.now_search_price == null);
  const sorted = [...checks].sort((a, b) => Number(a.verified_price == null) - Number(b.verified_price == null) || old(a) - old(b) || (a.verified_price ?? 0) - (b.verified_price ?? 0));
  return (
    <Row title="All seller checks" value={checks.length ? `${checks.length} in the last 2 days` : "None in the last 2 days"}>
      {sorted.map((v) => (
        <div key={v.id} className="offer-row">
          <span className="num">{v.verified_price != null ? money(v.verified_price) : v.status === "source_error" ? "?" : "–"}</span>
          <div className="min-w-0">
            <p><Airlines codes={v.offer.carriers} />, {spanText(v.offer)}</p>
            <p className="text-sm text-muted">{checkNote(v)}. Checked {ago(v.checked_at)}{v.verified_price !== v.search_price && `, when the search showed ${money(v.search_price)}`}.</p>
            <p className="text-sm text-muted">{v.offer.itineraries.map((i) => i.flights.join(", ")).join(" / ")}</p>
            {v.error && <details className="tech"><summary>Technical details</summary><code>{v.error}</code></details>}
            {v.tickets.some((t) => t.quotes.length) && <details className="tech mt-1"><summary>All sellers found</summary><Sellers v={v} /></details>}
          </div>
          <div className="flex flex-col items-end gap-1.5 text-right">
            <BookLinks offer={v.offer} />
            <button type="button" className="link text-sm" onClick={() => onWatch(v.offer)}>{watching(v.offer) ? "Stop watching" : "Watch"}</button>
          </div>
        </div>
      ))}
      <p className="mt-2 text-sm text-muted">{checks.length ? `${about} Prices move, so check again before you book.` : "When FlightLens checks a price with the airlines, every seller it found is listed here."}</p>
    </Row>
  );
}
