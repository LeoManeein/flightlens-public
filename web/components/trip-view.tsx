"use client";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Fragment, useCallback, useEffect, useState } from "react";
import { HistoryChart } from "@/components/history-chart";
import { Badge, Bag, BookLinks, Button, Card, Field, ItineraryLine, JobBanner, Status, inputCls, useJob } from "@/components/ui";
import { api, Beat, Budget, History, Offer, OfferCheck, Results, Trip, Verification, Watch, WatchStatus } from "@/lib/api";
import { ago, day, money, stay, when } from "@/lib/format";

export default function TripView() {
  const name = useSearchParams().get("name") ?? "";
  const [trip, setTrip] = useState<Trip | null>(null);
  const [res, setRes] = useState<Results | null>(null);
  const [hist, setHist] = useState<History | null>(null);
  const [budget, setBudget] = useState<Budget | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const q = encodeURIComponent(name);

  const load = useCallback(() => {
    Promise.all([api<Trip>(`/api/trips/${q}`), api<Results>(`/api/trips/${q}/results`), api<History>(`/api/trips/${q}/history`),
      api<Budget>("/api/budget")])
      .then(([t, r, h, b]) => { setTrip(t); setRes(r); setHist(h); setBudget(b); setErr(null); })
      .catch((e) => setErr(String(e)));
  }, [q]);
  useEffect(load, [load]);
  const { job, error, run, busy } = useJob(load);

  const saveWatch = async (watch: Watch[]) => {
    if (!trip) return;
    await api(`/api/trips/${q}`, { method: "PUT", body: JSON.stringify({ ...trip, watch }) });
    load();
  };
  const watchOffer = (o: Offer) => {
    if (!trip) return;
    const [out, back] = o.itineraries;
    saveWatch([...trip.watch, {
      label: `${o.carriers.join("+")} ${out.depart.slice(5, 10)}–${(back ?? out).depart.slice(5, 10)}`,
      out_date: out.depart.slice(0, 10), out_flights: out.flights,
      ret_date: back ? back.depart.slice(0, 10) : null, ret_flights: back ? back.flights : [],
    }]);
  };

  if (err) return <p className="text-rose-600">{err}</p>;
  if (!trip || !res) return <p className="text-slate-500">Loading…</p>;
  const target = trip.target_price;
  const canVerify = !!budget?.key_configured && (budget?.manual_available ?? 0) >= 2;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <div className="text-sm text-slate-500">{trip.name}</div>
          <h1 className="text-2xl font-semibold">{trip.origin} ⇄ {trip.destination}</h1>
          <div className="mt-1 flex flex-wrap gap-2 text-xs">
            {target != null && <Badge tone="blue">target {money(target)}</Badge>}
            <Badge>≤{trip.prefs.max_stops} stop{trip.prefs.max_stops === 1 ? "" : "s"}</Badge>
            {trip.prefs.max_duration_hours && <Badge>≤{trip.prefs.max_duration_hours}h each way</Badge>}
            {trip.prefs.carry_on_required && <Badge>carry-on required</Badge>}
            {trip.prefs.min_hours_at_destination && <Badge>≥{trip.prefs.min_hours_at_destination}h there</Badge>}
            {trip.monitor.enabled ? <Badge tone="blue">tracked daily {trip.monitor.times.join(", ")}</Badge> : <Badge>not tracked</Badge>}
            <span className="text-slate-500">last search {ago(res.run?.started_at)}</span>
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          <Link href={`/edit?name=${q}`}><Button variant="secondary">Edit trip</Button></Link>
          <Button variant="secondary" disabled={busy} onClick={() => run(name, "search")} title="Refresh all configured dates, free">Search all dates</Button>
          <Button variant="secondary" disabled={busy || !canVerify || !res.run} onClick={() => run(name, "verify")}
            title="Check selected options from the last search using SerpApi">Check sellers from last search</Button>
          <Button disabled={busy || !canVerify} onClick={() => run(name, "track")}>Search all + check sellers</Button>
        </div>
      </div>
      <JobBanner job={job} error={error} />
      {budget && (
        <p className="text-xs text-slate-500">
          Search refreshes all configured round trips and one-way dates for free. Seller checks use SerpApi on selected results across those categories,
          within your budget; unchecked fares remain unconfirmed. Watched flights are checked first. A check typically costs 2–4 searches,
          with cached responses free. SerpApi: {budget.remaining}/{budget.cap} left this month.
        </p>
      )}

      {!res.run ? (
        <Card><p className="text-slate-600">No search yet. Click <b>Search</b> — it’s free.</p></Card>
      ) : (
        <>
          <BeatCard beat={res.price_to_beat} target={target} watched={res.watched}
            onUnwatch={(i) => saveWatch(trip.watch.filter((_, j) => j !== i))} />
          <Verifications vs={res.verifications} target={res.price_to_beat?.price ?? target} onWatch={watchOffer} />
          {(trip.outbound_dates ?? []).length > 0 && <Card title="Outbound cash fares · one-way">
            <p className="mb-2 text-xs text-slate-500">Search prices have unconfirmed sellers and bags. Checked fares are shown separately below each result.</p>
            {(res.outbound_only ?? []).map((result) => <div key={result.depart} className="mt-3">
              <div className="font-semibold">{day(result.depart)}</div>
              {result.status === "source_error" ? <p className="text-sm text-rose-600">Search failed: {result.error}</p> :
                result.options.length ? <OfferList offers={result.options} /> : <p className="text-sm text-slate-500">No matching outbound fares found.</p>}
            </div>)}
            {!res.outbound_only?.length && <p className="text-sm text-slate-500">Run a search to see outbound fares.</p>}
          </Card>}
          {(trip.inbound_dates ?? []).length > 0 && <Card title="Inbound cash fares · one-way">
            <p className="mb-2 text-xs text-slate-500">Search prices have unconfirmed sellers and bags. Checked fares are shown separately below each result.</p>
            {(res.inbound_only ?? []).map((result) => <div key={result.depart} className="mt-3">
              <div className="font-semibold">{day(result.depart)}</div>
              {result.status === "source_error" ? <p className="text-sm text-rose-600">Search failed: {result.error}</p> :
                result.options.length ? <OfferList offers={result.options} /> : <p className="text-sm text-slate-500">No matching inbound fares found.</p>}
            </div>)}
            {!res.inbound_only?.length && <p className="text-sm text-slate-500">Run a search to see inbound fares.</p>}
          </Card>}
          <Weekends res={res} target={target} />
        </>
      )}

      <div className="grid gap-4 md:grid-cols-2">
        <Card title="Price history">
          {hist && hist.runs.length > 0 ? <HistoryChart runs={hist.runs} target={target} /> : <p className="text-sm text-slate-500">Builds up as searches run.</p>}
          {res.reference.length > 0 && (
            <ul className="mt-3 space-y-0.5 text-xs text-slate-500">
              {res.reference.map((r, i) => <li key={i}>Reference (historical, not current): {money(r.price)} — {r.description}</li>)}
            </ul>
          )}
        </Card>
        <QuoteCard trip={name} hist={hist} onSaved={load} />
      </div>
      <p className="text-xs text-slate-500">
        Search prices come from Google Flights (via Fli) at search time, seller unverified. “Airline-direct” prices come from Google Flights’ booking
        options via SerpApi: the cheapest fare sold by the airline itself that meets your carry-on rule. Always confirm on the airline’s site before booking.
        “2 one-ways” are separate tickets: no protection if a delay breaks the trip.
      </p>
    </div>
  );
}

function BeatCard({ beat, target, watched, onUnwatch }: {
  beat: Beat | null; target: number | null; watched: WatchStatus[]; onUnwatch: (i: number) => void;
}) {
  if (!beat && !watched.length) return null;
  return (
    <div className="grid gap-4 md:grid-cols-2">
      {beat && (
        <Card title="Price to beat">
          <div className="flex flex-wrap items-baseline gap-3">
            <span className="num text-3xl font-semibold text-emerald-600">{money(beat.price)}</span>
            <span className="text-sm">{beat.seller}</span>
            <Badge tone={beat.source === "user_reported" ? "blue" : "green"}>{beat.source === "user_reported" ? "your quote" : "airline-direct"}</Badge>
          </div>
          <div className="mt-1 text-sm text-slate-600 dark:text-slate-300">{day(beat.depart)} – {day(beat.ret)} · <span className="font-mono text-xs">{beat.flights}</span></div>
          <p className="mt-2 text-xs text-slate-500">
            Best known price from any source ({ago(beat.at)}). New options are compared against this
            {target != null && <> · stretch target {money(target)}</>}. Delete the quote below once it’s no longer bookable.
          </p>
        </Card>
      )}
      {watched.map((w, i) => {
        const p = w.latest_check?.verified_price;
        const diff = p != null && beat ? p - beat.price : null;
        return (
          <Card key={i} title={`Watching · ${w.label}`} actions={<button className="text-xs text-rose-600" onClick={() => onUnwatch(i)}>stop watching</button>}>
            <div className="font-mono text-xs">{w.flights}</div>
            <div className="text-sm text-slate-500">{day(w.out_date)}{w.ret_date && <> – {day(w.ret_date)}</>}</div>
            <div className="mt-2 flex flex-wrap items-baseline gap-3">
              <span className="num text-2xl font-semibold">{money(p)}</span>
              <span className="text-sm text-slate-500">airline-direct {w.latest_check ? `· ${w.latest_check.fares ?? ""} · ${ago(w.latest_check.checked_at)}` : "· not checked yet"}</span>
              {diff != null && <Badge tone={diff <= 0 ? "green" : "gray"}>{diff <= 0 ? `beats by ${money(-diff)}` : `${money(diff)} above best`}</Badge>}
            </div>
            <div className="mt-1 text-xs text-slate-500">
              {w.in_latest_search ? <>In the latest search at {money(w.search_price)} (seller unverified)</> : "Not in the latest search results"}
              {w.history.length > 1 && <> · airline-direct history: {w.history.map((h) => money(h.price)).join(" → ")}</>}
            </div>
            <p className="mt-1 text-xs text-slate-500">Re-checked first on every tracking run.</p>
          </Card>
        );
      })}
    </div>
  );
}

function Verifications({ vs, target, onWatch }: { vs: Verification[]; target: number | null; onWatch: (o: Offer) => void }) {
  const [open, setOpen] = useState<number | null>(null);
  if (!vs.length) return null;
  const stale = (v: Verification) => (v.outdated || v.now_search_price == null ? 1 : 0);  // current checks first
  const sorted = [...vs].sort((a, b) => stale(a) - stale(b) || (a.verified_price ?? 1e9) - (b.verified_price ?? 1e9));
  return (
    <Card title="Seller-checked options">
      <div className="space-y-2">
        {sorted.map((v) => (
          <div key={v.id} className="rounded-lg border border-slate-200 p-3 dark:border-slate-800">
            <div className="flex flex-wrap items-center gap-3">
              <span className={`num text-xl font-semibold ${v.verified_price != null && target != null && v.verified_price <= target ? "text-emerald-600" : ""}`}>
                {money(v.verified_price)}
              </span>
              {v.verified_price != null && v.verified_price !== v.search_price && (
                <span className="num text-xs text-slate-500 line-through" title="price shown in search">{money(v.search_price)}</span>
              )}
              <Status value={v.status} />
              {v.verified_price != null && <Bag value={v.carry_on} />}
              {v.verified_price != null && <span className="text-sm text-slate-600 dark:text-slate-300">{v.fares}</span>}
              <Badge>{v.offer.ticketing === "single_ticket" ? "1 ticket" : "2 one-ways"}</Badge>
              {v.verified_price != null && <TripFacts pto={v.pto_days} days={v.days_there} hours={v.stay_hours} value={v.effective_cost} />}
              <span className="text-xs text-slate-500">checked {ago(v.checked_at)}</span>
              {v.watched ? <Badge tone="blue">watching</Badge>
                : <button className="text-xs text-sky-600" onClick={() => onWatch(v.offer)}>watch these flights</button>}
              <button className="ml-auto text-xs text-sky-600" onClick={() => setOpen(open === v.id ? null : v.id)}>
                {open === v.id ? "hide sellers" : "all sellers"}
              </button>
            </div>
            <div className="mt-2 space-y-1">{v.offer.itineraries.map((it, i) => <ItineraryLine key={i} it={it} />)}</div>
            <div className="mt-1"><BookLinks links={v.offer.links} /></div>
            {v.error && <p className="mt-1 text-xs text-rose-600">{v.error}</p>}
            {v.verified_price != null && v.outdated && (
              <p className="mt-1 text-xs text-amber-600">Likely outdated: the lowest fare for these flights is now {money(v.now_search_price)}, above this check.</p>
            )}
            {v.verified_price != null && v.now_search_price == null && (
              <p className="mt-1 text-xs text-amber-600">Not in the latest search: these flights may be gone or repriced.</p>
            )}
            {v.rule_reasons.length > 0 && (
              <p className="mt-1 text-xs text-amber-600">Checked before your current rules — now fails: {v.rule_reasons.join("; ")}</p>
            )}
            {open === v.id && (
              <div className="mt-3 grid gap-3 md:grid-cols-2">
                {v.tickets.map((t, i) => (
                  <table key={i} className="w-full text-xs">
                    <caption className="pb-1 text-left font-medium">{t.flights.join(" ")}{!t.found && " — not found"}</caption>
                    <tbody>
                      {[...t.quotes].sort((a, b) => a.price - b.price).map((qq, j) => (
                        <tr key={j} className={qq === t.chosen || (t.chosen && qq.seller === t.chosen.seller && qq.price === t.chosen.price) ? "font-semibold" : ""}>
                          <td className="py-0.5">{qq.seller} {qq.airline_direct ? <Badge tone="green">airline</Badge> : <Badge>agency</Badge>}</td>
                          <td>{qq.fare_name ?? ""}</td>
                          <td className="num text-right">{money(qq.price)}</td>
                          <td className="pl-2"><Bag value={qq.carry_on} /></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                ))}
              </div>
            )}
          </div>
        ))}
      </div>
      <p className="mt-2 text-xs text-slate-500">Seller checks from the last 48 h · latest {when(sorted.map((v) => v.checked_at).sort().at(-1))} · prices move, re-check before booking.</p>
    </Card>
  );
}

function Weekends({ res, target }: { res: Results; target: number | null }) {
  const [open, setOpen] = useState<string | null>(null);
  return (
    <Card title="Every date pair · best value first">
      <table className="w-full text-sm">
        <thead className="text-left text-xs text-slate-500">
          <tr><th className="py-1">Dates</th><th>Price</th><th title="Workdays used, holidays excluded">PTO</th><th title="Calendar days at the destination, landing and leaving day included">Days there</th>
            <th className="hidden sm:table-cell" title="Price + PTO − value of time there">Value</th><th className="hidden md:table-cell">Status</th><th /></tr>
        </thead>
        <tbody>
          {res.pairs.map((p) => {
            const key = `${p.depart}|${p.ret}`;
            const best = p.options[0];
            return (
              <Fragment key={key}>
                <tr className="cursor-pointer border-t border-slate-100 hover:bg-slate-50 dark:border-slate-800 dark:hover:bg-slate-800/50"
                  onClick={() => setOpen(open === key ? null : key)}>
                  <td className="py-2">
                    {day(p.depart)} – {day(p.ret)}
                    {(p.depart_holiday || p.ret_holiday) && <span className="ml-2"><Badge tone="blue">{p.ret_holiday ?? p.depart_holiday}</Badge></span>}
                  </td>
                  <td className="num">
                    {p.verified ? (
                      <span title={`${p.verified.fares ?? ""}: airline-direct, checked ${ago(p.verified.checked_at)}`}>
                        <span className="font-semibold text-emerald-600">{money(p.verified.price)} ✓</span>
                        <span className="ml-1 text-xs text-slate-400">checked {ago(p.verified.checked_at)}</span>
                      </span>
                    ) : <span className={`font-semibold ${best && target != null && best.price <= target ? "text-emerald-600" : ""}`}>{best ? money(best.price) : "—"}</span>}
                    {p.verified && p.verified.search_price !== p.verified.price && (
                      <div className="text-xs text-slate-400">
                        {p.verified.search_carry_on === "excluded" ? "lowest fare (no carry-on)" : "search"} {money(p.verified.search_price)}
                      </div>
                    )}
                    {p.older_check && (
                      <div className="text-xs text-amber-600/80"
                        title={`${p.older_check.flights} (${p.older_check.fares ?? ""}), checked ${ago(p.older_check.checked_at)}: ${p.older_check.why}`}>
                        {money(p.older_check.price)} old check · likely outdated
                      </div>
                    )}
                  </td>
                  <td className="num">{best?.pto_days ?? "—"}</td>
                  <td className="num" title={best ? `${stay(best.stay_hours)} from landing to leaving` : undefined}>{best?.days_there != null ? `${best.days_there} days` : "—"}</td>
                  <td className="num hidden text-slate-500 sm:table-cell">
                    {(() => {
                      const vals = [best?.effective_cost, p.verified?.effective_cost].filter((x): x is number => x != null);
                      return vals.length ? money(Math.min(...vals)) : "";
                    })()}
                  </td>
                  <td className="hidden md:table-cell"><Status value={p.status} /></td>
                  <td className="whitespace-nowrap text-right text-xs text-sky-600"
                    title={`${p.n_passing} meet every rule · ${p.n_needs_fare} need a higher fare for a carry-on · ${p.n_rejected} rejected`}>
                    {open === key ? "▲" : `${p.n_passing} ok${p.n_needs_fare ? ` · ${p.n_needs_fare} need fare` : ""} ▼`}
                  </td>
                </tr>
                {open === key && (
                  <tr><td colSpan={7} className="pb-3">
                    {p.errors.map((e, i) => <p key={i} className="text-xs text-rose-600">{e}</p>)}
                    {p.verified && (
                      <>
                        <div className="mt-2 text-xs font-semibold uppercase text-emerald-700 dark:text-emerald-400">
                          Airline-direct {money(p.verified.price)} · {p.verified.fares} · checked {ago(p.verified.checked_at)}
                        </div>
                        <OfferList offers={[{ ...p.verified.offer, price: p.verified.price, carry_on: p.verified.carry_on }]} />
                      </>
                    )}
                    {p.older_check && (
                      <div className="opacity-70">
                        <div className="mt-3 text-xs font-semibold uppercase text-amber-600">
                          Older check, likely outdated: {money(p.older_check.price)} · {p.older_check.fares} · checked {ago(p.older_check.checked_at)} · {p.older_check.why}
                        </div>
                        {p.older_check.in_search
                          ? <p className="text-xs text-slate-500">Those flights ({p.older_check.flights}) are listed below at today&apos;s lowest fare.</p>
                          : <OfferList offers={[{ ...p.older_check.offer, price: p.older_check.price, carry_on: p.older_check.carry_on }]} />}
                      </div>
                    )}
                    {p.options.length > 0 && <div className="mt-3 text-xs font-semibold uppercase text-slate-500">Meets every rule</div>}
                    <OfferList offers={p.options} />
                    {p.needs_fare.length > 0 && (
                      <>
                        <div className="mt-3 text-xs font-semibold uppercase text-slate-500">
                          Needs a higher fare for a carry-on{p.n_needs_fare > p.needs_fare.length ? ` · cheapest ${p.needs_fare.length} of ${p.n_needs_fare}` : ""}
                        </div>
                        <p className="text-xs text-slate-500">
                          These meet every other rule. The price shown is the lowest fare, which has no full carry-on; the fare with one costs more. A seller check finds that price.
                        </p>
                        <OfferList offers={p.needs_fare} />
                      </>
                    )}
                    {p.rejected.length > 0 && (
                      <>
                        <div className="mt-3 text-xs font-semibold uppercase text-slate-500">Cheapest rejected</div>
                        <OfferList offers={p.rejected} />
                      </>
                    )}
                  </td></tr>
                )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </Card>
  );
}

function OfferList({ offers }: { offers: Offer[] }) {
  return (
    <div className="mt-2 space-y-2">
      {offers.map((o) => (
        <div key={o.key + o.ticketing} className="rounded-lg bg-slate-50 p-2 dark:bg-slate-800/50">
          <div className="mb-1 flex flex-wrap items-center gap-2">
            <span className="num font-semibold">{money(o.price)}</span>
            <Badge>{o.ticketing === "single_ticket" ? "1 ticket" : "2 one-ways"}</Badge>
            <Bag value={o.carry_on} />
            <TripFacts pto={o.pto_days} days={o.days_there} hours={o.stay_hours} value={o.effective_cost} />
            <span className="ml-auto"><BookLinks links={o.links} /></span>
          </div>
          {o.check && <CheckLine check={o.check} />}
          {o.itineraries.map((it, i) => <ItineraryLine key={i} it={it} />)}
          {o.reasons?.map((r, i) => <p key={i} className="text-xs text-rose-600">✗ {r}</p>)}
        </div>
      ))}
    </div>
  );
}

function QuoteCard({ trip, hist, onSaved }: { trip: string; hist: History | null; onSaved: () => void }) {
  const [form, setForm] = useState({ depart: "", ret: "", price: "", seller: "", note: "", flights: "" });
  useEffect(() => {
    api<{ defaults: { quote_seller: string | null } }>("/api/settings/defaults")
      .then((r) => setForm((f) => ({ ...f, seller: f.seller || r.defaults.quote_seller || "" })));
  }, []);
  const [msg, setMsg] = useState<string | null>(null);
  const save = async () => {
    try {
      await api(`/api/trips/${encodeURIComponent(trip)}/quotes`, { method: "POST", body: JSON.stringify({ ...form, price: Number(form.price) }) });
      setMsg("saved"); setForm({ ...form, price: "", note: "", flights: "" }); onSaved();
    } catch (e) { setMsg(String(e)); }
  };
  return (
    <Card title="Prices you saw yourself">
      <div className="grid grid-cols-2 gap-2">
        <Field label="Depart"><input type="date" className={inputCls} value={form.depart} onChange={(e) => setForm({ ...form, depart: e.target.value })} /></Field>
        <Field label="Return"><input type="date" className={inputCls} value={form.ret} onChange={(e) => setForm({ ...form, ret: e.target.value })} /></Field>
        <Field label="Price (USD)"><input type="number" className={inputCls} value={form.price} onChange={(e) => setForm({ ...form, price: e.target.value })} /></Field>
        <Field label="Seller"><input className={inputCls} value={form.seller} onChange={(e) => setForm({ ...form, seller: e.target.value })} /></Field>
      </div>
      <div className="mt-2 flex items-end gap-2">
        <div className="flex-1"><Field label="Flights (optional)"><input className={inputCls} placeholder="WS100 WS200 / AC300 AC400" value={form.flights}
          onChange={(e) => setForm({ ...form, flights: e.target.value.toUpperCase() })} /></Field></div>
        <div className="flex-1"><Field label="Note"><input className={inputCls} value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} /></Field></div>
        <Button disabled={!form.depart || !form.ret || !form.price || !form.seller} onClick={save}>Save</Button>
      </div>
      {msg && <p className="mt-1 text-xs text-slate-500">{msg}</p>}
      <ul className="mt-3 space-y-1 text-sm">
        {hist?.quotes.map((qq, i) => (
          <li key={i} className="flex flex-wrap gap-2">
            <span className="num font-semibold">{money(qq.price)}</span>
            <span>{qq.seller}</span>
            <span className="text-slate-500">{day(qq.depart)} – {day(qq.ret)}{qq.flights && <> · <span className="font-mono text-xs">{qq.flights}</span></>}{qq.note && <> · {qq.note}</>} · {ago(qq.created_at)}</span>
            <button className="text-xs text-rose-600" onClick={async () => { await api(`/api/trips/${encodeURIComponent(trip)}/quotes/${qq.id}`, { method: "DELETE" }); onSaved(); }}>delete</button>
          </li>
        ))}
      </ul>
    </Card>
  );
}

function CheckLine({ check }: { check: OfferCheck }) {
  if (check.status !== "verified" || check.price == null) {
    return <p className="mb-1 text-xs text-slate-500">Seller check {ago(check.checked_at)}: <Status value={check.status} /></p>;
  }
  return check.outdated ? (
    <p className="mb-1 text-xs text-amber-600">
      Airline-direct {money(check.price)} ({check.fares}) checked {ago(check.checked_at)}: likely outdated, the lowest fare is higher now
    </p>
  ) : (
    <p className="mb-1 text-xs text-emerald-700 dark:text-emerald-400">
      Airline-direct {money(check.price)} ✓ ({check.fares}) checked {ago(check.checked_at)} {check.carry_on && <Bag value={check.carry_on} />}
    </p>
  );
}

function TripFacts({ pto, days, hours, value }: { pto?: number | null; days?: number | null; hours?: number | null; value?: number | null }) {
  return (
    <span className="text-xs text-slate-500">
      {pto != null && <>{pto} PTO day{pto === 1 ? "" : "s"}</>}
      {days != null && <> · <span title={hours != null ? `${stay(hours)} from landing to leaving` : undefined}>{days} days there</span></>}
      {value != null && <> · value {money(value)}</>}
    </span>
  );
}
