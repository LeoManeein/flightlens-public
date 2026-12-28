"use client";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Button, Pill, Technical } from "@/components/kit";
import { api, Budget, problems, RunSummary } from "@/lib/api";
import { ago, clock, grouped, dayAndTime, list, money, onMyClock, plural } from "@/lib/format";
import { checksFailed, confirmedCount, failedAll, noTotal, notConfirmed, overLimit, searchCount, tooFew } from "@/lib/jobs";
import { useMe } from "@/lib/me";
import { stopsName } from "@/lib/trips";

type Upcoming = { id: string; trip: string; next_run: string | null; waiting_until: string | null; paid_limit: number; trip_limit: number };
type Data = { runs: RunSummary[]; alerted: RunSummary[]; upcoming: Upcoming[]; budget: Budget; home: { online: boolean | null; last_seen: string | null } };
type Provider = { plan_name: string; searches_per_month: number; plan_searches_left: number; this_month_usage: number };

const cap = (s: string) => s[0].toUpperCase() + s.slice(1);
const goesTo = (r: RunSummary) => (r.cities ? stopsName(r.cities) : r.city);

export default function Activity() {
  const [data, setData] = useState<Data | null>(null);
  const [lost, setLost] = useState(false);
  const load = useCallback(() => {
    Promise.all([api<Pick<Data, "runs" | "upcoming">>("/api/jobs?limit=100"), api<{ runs: RunSummary[] }>("/api/jobs?limit=100&alerts=true"), api<Budget>("/api/budget"), api<Data["home"]>("/api/home")])
      .then(([jobs, alerted, budget, home]) => { setData({ ...jobs, alerted: alerted.runs, budget, home }); setLost(false); }).catch(() => setLost(true));
  }, []);
  const running = data?.runs.some((j) => j.status === "running");
  useEffect(() => {
    load();
    const back = () => { if (document.visibilityState === "visible") load(); };
    document.addEventListener("visibilitychange", back);
    return () => document.removeEventListener("visibilitychange", back);
  }, [load]);
  useEffect(() => {
    if (!running) return;
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, [running, load]);

  return (
    <div className="page">
      <h1>Activity</h1>
      {lost && <div role="alert" className="warn mt-4 flex flex-wrap items-center justify-between gap-3"><p className="font-medium">Couldn’t load the latest activity.</p><Button onClick={load}>Try again</Button></div>}
      {!data ? !lost && <p className="mt-4 text-muted">Loading…</p> : <>
        <div className="now">
          <PaidChecks b={data.budget} reload={load} />
          <Next upcoming={data.upcoming} runs={data.runs} home={data.home} />
        </div>
        <Runs runs={data.runs} alerted={data.alerted} onRefresh={load} />
      </>}
    </div>
  );
}

function PaidChecks({ b, reload }: { b: Budget; reload: () => void }) {
  const friend = useMe()?.role === "friend";
  const [asked, setAsked] = useState<{ text: string; error?: string } | null>(null);
  const [year, month] = b.month.split("-").map(Number);
  const name = (style: "long" | "short") => new Date(year, month - 1, 1).toLocaleDateString("en-US", { month: style });
  const today = new Date().getDate();
  const byDay = Array.from({ length: today }, (_, i) => b.daily.find((d) => Number(d.day.slice(8, 10)) === i + 1)?.calls ?? 0);
  const most = Math.max(1, ...byDay);
  const kept = Math.min(b.reserve, b.remaining);
  const share = (n: number) => `${Math.min(100, (n / Math.max(1, b.cap)) * 100)}%`;
  const compare = () => {
    setAsked({ text: "Asking…" });
    api<Provider>("/api/budget/provider").then((p) => {
      setAsked({ text: `SerpApi counts ${grouped(p.this_month_usage)} used, with ${grouped(p.plan_searches_left)} of ${grouped(p.searches_per_month)} left.` });
      reload();
    }).catch((e) => setAsked({ text: "Couldn’t get SerpApi’s count.", error: problems(e)[0] }));
  };
  return (
    <section aria-label="Paid checks">
      <p className="text-sm text-muted">Paid checks left in {name("long")}</p>
      <p className="num price mt-2">{grouped(b.remaining)}</p>
      <div className="meter" role="img" aria-label={`${grouped(b.used)} of ${grouped(b.cap)} used, ${grouped(kept)} kept for searches you start`}><i style={{ width: share(b.used) }} /><u style={{ width: share(kept) }} /></div>
      <p className="text-sm text-muted">{grouped(b.used)} of {grouped(b.cap)} used. {kept > 0 && `The striped part, ${grouped(kept)}, is kept for searches you start yourself.`}</p>
      {b.key_configured && <p className="mt-1 text-sm text-muted">{b.checked_at ? `SerpApi’s own count, from ${ago(b.checked_at)}, plus anything FlightLens used since.` : "SerpApi couldn’t be asked, so this is FlightLens’s own count and may be low."}</p>}
      <p className="mt-1 text-sm text-muted">{friend ? "Every flight search uses these, and so does confirming a price with the airline." : "Paid checks confirm prices with the airline. Each option takes 2 to 4."}</p>
      {b.ledger_used > 0 && <>
        <div className="days" role="img" aria-label={`Paid checks used each day in ${name("long")}, ${byDay[today - 1]} today`}>
          {byDay.map((n, i) => <i key={i} style={{ height: `${(n / most) * 100}%` }} title={`${name("short")} ${i + 1}: ${n}`} />)}
        </div>
        <p className="mt-1 flex justify-between text-sm text-muted"><span>{name("short")} 1</span><span>{byDay[today - 1]} today</span></p>
      </>}
      {!b.key_configured && <>
        <p className="mt-3 text-sm font-medium">Paid checks aren’t set up, so prices can’t be confirmed with the airline.</p>
        <Technical lines={["SERPAPI_API_KEY isn’t set."]} />
      </>}
      <p className="mt-3 text-sm"><button type="button" className="link" onClick={compare}>Ask SerpApi again, free</button> <span className="text-muted">or <Link className="link" href="/settings">change the limit</Link></span></p>
      <div role="status">{asked && <p className="mt-1.5 text-sm">{asked.text}</p>}</div>
      {asked?.error && <Technical lines={[asked.error]} />}
    </section>
  );
}

const NEXT = 5;

function Next({ upcoming, runs, home }: { upcoming: Upcoming[]; runs: RunSummary[]; home: Data["home"] }) {
  const soon = upcoming.filter((u) => u.next_run).sort((a, b) => a.next_run!.localeCompare(b.next_run!));
  const [all, setAll] = useState(false);
  const last = (trip: string) => runs.find((r) => r.trip === trip), city = (trip: string) => last(trip)?.city ?? trip;
  // Where it goes, or the trip's own name when two of these trips start with the same city.
  const name = ({ trip }: Upcoming) => { const run = last(trip); return (upcoming.some((x) => x.trip !== trip && city(x.trip) === city(trip)) ? null : run && goesTo(run)) ?? trip; };
  const waiting = upcoming.filter((u) => u.waiting_until).sort((a, b) => a.waiting_until!.localeCompare(b.waiting_until!));
  const first = soon.filter((u) => u.next_run === soon[0].next_run), later = soon.slice(first.length), few = all ? later : later.slice(0, NEXT);
  const limit = (n: number) => (n ? `up to ${plural(n, "paid check")}` : "no paid checks"), sameLimit = first.every((u) => u.paid_limit === first[0].paid_limit);
  const paced = first.some((u) => u.paid_limit > 0 && u.paid_limit < u.trip_limit);
  return (
    <section aria-label="What runs next">
      {waiting.length > 0 && <div className="mb-4.5 border-b border-line pb-3.5">
        <p className="font-medium">Waiting for your home computer</p>
        {waiting.map((u) => <p key={u.id} className="mt-1 break-words text-sm text-muted">{name(u)} starts about two minutes after it wakes up{u.paid_limit > 0 ? `, or at ${clock(onMyClock(u.waiting_until!))} with ${limit(u.paid_limit)}` : `. If it hasn’t by ${clock(onMyClock(u.waiting_until!))}, prices can’t be checked`}.</p>)}
      </div>}
      <p className="text-sm text-muted">Next automatic search</p>
      <p className="mb-0.5 mt-1.5 text-2xl font-medium tracking-tight">{soon.length ? cap(dayAndTime(soon[0].next_run!)) : "None planned"}</p>
      {soon.length ? <>
        <p className="break-words text-muted">{sameLimit ? `${list(first.map(name))}. ${cap(limit(first[0].paid_limit))}${first.length > 1 && first[0].paid_limit ? " each" : ""}` : list(first.map((u) => `${name(u)} (${limit(u.paid_limit)})`))}.{paced && ` That’s fewer than ${first.length > 1 ? "a trip’s own limit" : `the trip’s limit of ${first[0].trip_limit}`}, so the month’s checks last.`}</p>
        {few.map((u) => <p key={u.id} className="mt-1 break-words text-sm text-muted">Then {name(u)}, {dayAndTime(u.next_run!)}</p>)}
        {later.length > few.length && <button type="button" className="link mt-1.5 text-sm" onClick={() => setAll(true)}>Show {later.length - few.length} more</button>}
      </> : <p className="text-muted">Turn on automatic searches in a trip.</p>}
      <div className="mb-3.5 mt-4.5 border-t border-line" />
      {home.online !== null && <><p className={`home flex items-center gap-2.5 font-medium ${home.online ? "on" : ""}`}>{home.online ? "Your home computer is connected" : "Your home computer isn’t connected"}</p>
      <p className="mt-1 text-sm text-muted">{home.online ? "Free searches run there."
        : `${home.last_seen ? `Last seen ${dayAndTime(home.last_seen)}. ` : ""}Free searches can’t run until it is. Automatic searches wait for it for up to 6 hours, then use paid checks instead, within each trip’s limit.`}</p></>}
    </section>
  );
}

const FILTERS = [["all", "Everything"], ["alerts", "Alerts"], ["missed", "Couldn’t check"]] as const;
const SHOWN = 30;
const nothingSaved = (r: RunSummary) => r.status === "failed" && !!r.detail?.includes("no saved search");
/** What a run couldn't check: dates without an answer, and failed checks with the airline. */
const missedTags = (r: RunSummary): string[] => {
  const total = r.dates_total + r.one_way_total, failed = r.dates_failed + r.one_way_failed;
  if (nothingSaved(r)) return [];
  if (r.status === "failed" || failedAll(r) || (r.job === "verify" && r.checked > 0 && r.checks_failed === r.checked)) return ["Not checked"];
  return [failed ? `${failed} of ${total} not checked` : null, checksFailed(r)].filter((t) => t !== null);
};

/** `alerted` goes further back than `runs`, so an alert doesn’t drop off the list after a few weeks of searches. */
function Runs({ runs, alerted, onRefresh }: { runs: RunSummary[]; alerted: RunSummary[]; onRefresh: () => void }) {
  const [filter, setFilter] = useState<(typeof FILTERS)[number][0]>("all");
  const [all, setAll] = useState(false);
  const matching = [...(filter === "alerts" ? alerted : runs)].sort((a, b) => Date.parse(b.started_at) - Date.parse(a.started_at) || b.id - a.id).filter((r) => filter !== "missed" || missedTags(r).length);
  const shown = all ? matching : matching.slice(0, SHOWN);
  const days = new Map<string, RunSummary[]>();
  for (const r of shown) {
    const day = cap(dayAndTime(r.started_at).replace(/, [\d:]+ [AP]M$/, ""));
    days.set(day, [...(days.get(day) ?? []), r]);
  }
  if (!runs.length) return <div className="mt-6"><p className="font-medium">Nothing has run yet</p><p className="text-muted">Each search shows up here with what it found.</p></div>;
  return (
    <section aria-label="What happened" className="mt-5.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2>What happened</h2>
        <div role="group" aria-label="Show" className="flex flex-wrap items-center gap-2 text-sm">
          {FILTERS.map(([value, name]) => <Pill key={value} on={filter === value} onClick={() => setFilter(value)}>{name}</Pill>)}
          <button type="button" className="link ml-1" onClick={onRefresh}>Refresh</button>
        </div>
      </div>
      {!shown.length && <p className="mt-4 text-muted">{filter === "alerts" ? "No alerts yet." : "Every recent search got an answer."}</p>}
      {[...days].map(([day, items]) => (
        <div key={day}>
          <h3 className="mb-0.5 mt-5.5 text-sm !font-normal text-muted">{day}</h3>
          {items.map((r) => <Run key={r.id} r={r} />)}
        </div>
      ))}
      {matching.length > shown.length && <Button className="mt-4" onClick={() => setAll(true)}>Show {matching.length - shown.length} more</Button>}
    </section>
  );
}

function Run({ r }: { r: RunSummary }) {
  return (
    <details className="run">
      <summary>
        <span className="whitespace-nowrap text-sm text-muted">{clock(onMyClock(r.started_at))}</span>
        <span className="min-w-0 break-words"><Sentence r={r} /></span>
        <span className="flex flex-wrap justify-end gap-1.5">
          {r.alerts.length > 0 && <span className="tag alert">You got an alert</span>}
          {missedTags(r).map((t) => <span key={t} className="tag unknown">{t}</span>)}
        </span>
      </summary>
      <div>
        <p className="text-muted">{detailText(r)}</p>
        {[...new Set(r.alerts)].map((a) => { const n = r.alerts.filter((x) => x === a).length; return <p key={a} className="mt-1.5 text-muted">Alert sent{n > 1 && ` ${n} times`}: {a.replace("airline-direct", "confirmed by the airline")}</p>; })}
        {r.alerts.some((a) => /^[✈↓]/.test(a)) && <p className="mt-1.5 text-sm text-muted">An alert is about specific flights, so its price can differ from the trip’s lowest price above.</p>}
        {r.detail && <Technical className="mt-1.5" lines={[r.detail]} />}
        {r.city && r.trip && <Link href={`/trip?name=${encodeURIComponent(r.trip)}`} className="btn mt-3 max-w-full text-sm">Open {r.trip}</Link>}
        {!r.city && r.trip && <p className="mt-1.5 text-muted">This trip was deleted. Its history stays here.</p>}
      </div>
    </details>
  );
}

/** What one run found, as a sentence. In the past tense: an older run's price isn't today's. How many dates got no answer is in the tag beside it. */
function Sentence({ r }: { r: RunSummary }) {
  const city = goesTo(r) ?? (r.trip ? `${r.trip} (deleted)` : "this trip");
  const total = r.dates_total + r.one_way_total;
  const price = (n: number) => <b className="font-semibold">{money(n)}</b>;
  if (r.status === "running") return r.job === "verify" ? <>Confirming {city} prices with the airlines now.</> : <>Searching {city} now.</>;
  if (r.status === "skipped" && tooFew(r)) return <>Didn’t search {city}. There weren’t enough paid searches to use.</>;
  if (r.status === "skipped") return <>Skipped {city}. Another search for it was still running.</>;
  if (nothingSaved(r)) return <>Nothing to confirm for {city} yet. Search it first.</>;
  if (r.status === "failed") return r.detail?.includes("interrupted") ? <>The {city} search stopped before it finished.</> : <>Couldn’t check {city}. Something went wrong, so prices are unknown.</>;
  if (r.job === "verify") return !r.checked ? <>No {city} prices were confirmed.</>
    : r.checks_failed === r.checked ? <>Couldn’t check {city} with the airline. Prices are unknown.</>
    : r.tour ? <>{confirmedCount(r)} for {city}.</>
    : r.confirmed_price == null && r.one_way_confirmed != null ? <>{city} was {price(r.one_way_confirmed)} one way from the airline.</>
    : r.confirmed_price != null ? <>The lowest airline price for {city} was {price(r.confirmed_price)}.</> : <>Checked {plural(r.checked, "option")} for {city}. No airline price was confirmed.</>;
  if (!total) return <>{city} had no dates left to search.</>;
  if (failedAll(r)) return <>Couldn’t check {total === 1 ? city : `any of the ${r.tour ? searchCount(r, total) : `${total} ${city} date choices`}${r.tour ? ` for ${city}` : ""}`}{r.job === "track" && !r.checked && ", so there was nothing to confirm"}. Prices are unknown.</>;
  const found = r.confirmed_price ?? r.price, before = r.confirmed_price != null ? r.previous_confirmed : r.previous_price;
  if (found == null && r.edited) return <>Searched {city}, before you changed the trip.</>;
  if (found == null && noTotal(r)) return <>Couldn’t get a total for {city}, because some flights weren’t checked. The price is unknown.</>;
  if (found == null && r.none_listed) return <>No flights were listed for {city}.</>;
  if (found == null) return r.dates_total ? <>Nothing for {city} fits your rules.</> : r.one_way_confirmed != null ? <>{city} was {price(r.one_way_confirmed)} one way from the airline.</> : <>Checked {plural(total, "one-way date")} for {city}.</>;
  const lowest = <>The lowest {r.confirmed_price != null && "airline "}price for {city}</>, seller = r.confirmed_price != null ? "" : ", seller not confirmed";
  const move = before == null ? 0 : Math.round(found) - Math.round(before);
  if (before == null) return <>{lowest} was {price(found)}{seller}.</>;
  if (!move) return <>{lowest} was still {price(found)}{seller}.</>;
  return <>{lowest} {move < 0 ? "dropped" : "rose"} to {price(found)}{seller}, {money(Math.abs(move))} {move < 0 ? "less" : "more"} than last time.</>;
}

function detailText(r: RunSummary): string {
  const over = overLimit(r), failed = r.dates_failed + r.one_way_failed - over;
  const searched = list([r.dates_total && searchCount(r, r.dates_total), r.one_way_total && plural(r.one_way_total, "one-way date")].filter((x) => typeof x === "string"));
  return [
    r.trigger === "schedule" ? "Automatic search." : r.job === "verify" ? "You asked to confirm prices." : "You started this search.",
    searched && !over && `Searched ${searched}.`,
    over > 0 && `${over} of ${searchCount(r, r.dates_total + r.one_way_total)} weren’t searched, to stay within the limit of paid searches.`,
    failed > 0 && `${failed} got no answer, so ${failed === 1 ? "that price is" : "those prices are"} unknown.`,
    notConfirmed(r) && `Prices weren’t confirmed with the airline, because ${notConfirmed(r)}.`,
    r.checked > 0 && (r.tour ? `${confirmedCount(r)}.` : `Checked ${plural(r.checked, "option")} with the airline.`),
    r.reused > 0 && `${r.reused === 1 ? "One earlier airline check was" : `${r.reused} earlier airline checks were`} still valid, so ${r.reused === 1 ? "it was" : "they were"} used again.`,
    r.one_way_confirmed != null && r.dates_total > 0 && `The lowest one-way airline price was ${money(r.one_way_confirmed)}.`,
    r.checks_failed > 0 && `${r.checks_failed === 1 ? "One of those checks" : `${r.checks_failed} of those checks`} got no answer, so ${r.checks_failed === 1 ? "that airline price is" : "those airline prices are"} unknown.`,
    r.status !== "running" && `${r.serp_calls ? plural(r.serp_calls, "paid check") : "No paid checks"} used${r.backup_searches ? `, ${r.backup_searches} to fill in failed free searches` : ""}.`,
  ].filter(Boolean).join(" ");
}
