"use client";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { Check, Dollars, fullTime, ValueChips } from "@/components/form-controls";
import { useTheme } from "@/components/header";
import { Button, Choices, Field, Pill, Row, Technical } from "@/components/kit";
import { api, Budget, EmailAlerts, problems, Trip, WorkCalendar } from "@/lib/api";
import { exactMoney, monthDay, grouped, plural } from "@/lib/format";
import { forgetMe, useMe } from "@/lib/me";
import { chooseTheme, THEMES } from "@/lib/theme";
import { HowOften } from "@/components/how-often";
import { whenRuns } from "@/lib/search-times";
import { stopsRule } from "@/lib/trips";

type Defaults = { home_airport: string | null; quote_seller: string | null; prefs: Trip["prefs"]; monitor: Trip["monitor"] };
type Holiday = { date: string; name: string };
/** Each part is saved on its own, so one bad value doesn't hold back the others. */
type Settings = { calendar: WorkCalendar; defaults: Defaults; budget: Budget["settings"] };
const PATHS: Record<keyof Settings, string> = { calendar: "/api/settings/calendar", defaults: "/api/settings/defaults", budget: "/api/settings/budget" };
const NAMES: Record<keyof Settings, string> = { calendar: "Days off", defaults: "New trips", budget: "Paid checks" };

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);
const isGroup = (x: unknown): x is Record<string, unknown> => typeof x === "object" && x !== null && !Array.isArray(x);
/** How many settings differ, looking inside groups of settings. */
const changes = (a: unknown, b: unknown): number => isGroup(a) && isGroup(b)
  ? Object.keys(a).reduce((n, k) => n + changes(a[k], b[k]), 0) : Number(!same(a, b));
/** What's on screen with newly loaded settings under it: only what was changed on screen since `before` stays. */
const keepEdits = <T,>(screen: T, before: T, loaded: T): T => isGroup(screen) && isGroup(before) && isGroup(loaded)
  ? Object.fromEntries(Object.keys(loaded).map((k) => [k, keepEdits(screen[k], before[k], loaded[k])])) as T : same(screen, before) ? loaded : screen;

export default function SettingsPage() {
  const [saved, setSaved] = useState<Settings | null>(null);
  const [now, setNow] = useState<Settings | null>(null);
  const [holidays, setHolidays] = useState<Holiday[]>([]);
  const [alerts, setAlerts] = useState<boolean | null>(null), [mail, setMail] = useState<EmailAlerts | null>(null);
  const me = useMe();
  const [plan, setPlan] = useState<number | null>(null);
  const [lost, setLost] = useState(false);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [errors, setErrors] = useState<string[]>([]);

  const loadHolidays = useCallback(() => api<{ calendar: WorkCalendar; upcoming: Holiday[]; worked: { date: string; name: string | null }[] }>(PATHS.calendar).then((r) => {
    const today = new Date().toLocaleDateString("en-CA");
    const worked = r.worked.filter((h) => h.date >= today).map((h) => ({ date: h.date, name: h.name ?? "Holiday" }));
    setHolidays([...r.upcoming.filter((h) => !r.calendar.extra_days_off.includes(h.date)), ...worked].sort((a, b) => a.date.localeCompare(b.date)));
    return r.calendar;
  }), []);
  /** `before`: the saved settings until now. Settings changed on screen since then stay as they are. */
  const load = useCallback((before?: Settings) => Promise.all([
    loadHolidays(), api<{ defaults: Defaults }>(PATHS.defaults), api<Budget>("/api/budget"), api<{ webhook_configured: boolean; email: EmailAlerts }>("/api/alerts?limit=1"),
  ]).then(([calendar, d, b, a]) => {
    const all = { calendar, defaults: d.defaults, budget: b.settings };
    setSaved(all); setPlan(b.plan_limit); setAlerts(a.webhook_configured); setMail(a.email); setLost(false);
    setNow((n) => (n && before ? keepEdits(n, before, all) : all));
  }).catch(() => setLost(true)), [loadHolidays]);
  useEffect(() => { load(); }, [load]);

  if (lost) return <div className="page"><h1>Settings</h1><div role="alert" className="warn mt-4 flex flex-wrap items-center justify-between gap-3"><p className="font-medium">Couldn’t load your settings.</p><Button onClick={() => load()}>Try again</Button></div></div>;
  if (!saved || !now) return <div className="page"><h1>Settings</h1><p className="mt-4 text-muted">Loading…</p></div>;

  const { calendar: cal, defaults: d, budget } = now;
  const edit = (next: Partial<Settings>) => { setNow({ ...now, ...next }); setMessage(null); setErrors([]); };
  const setCal = (patch: Partial<WorkCalendar>) => edit({ calendar: { ...cal, ...patch } });
  const setD = (patch: Partial<Defaults>) => edit({ defaults: { ...d, ...patch } });
  const setPrefs = (patch: Partial<Trip["prefs"]>) => setD({ prefs: { ...d.prefs, ...patch } });
  const setBudget = (patch: Partial<Settings["budget"]>) => edit({ budget: { ...budget, ...patch } });
  const unsaved = changes(now, saved);
  const worked = cal.worked_holidays.filter((h) => holidays.some((x) => x.date === h)).length;

  const save = async () => {
    setSaving(true); setErrors([]);
    const done = { ...saved }, failed: string[] = [];
    for (const part of Object.keys(PATHS) as (keyof Settings)[]) {
      if (same(now[part], saved[part])) continue;
      try {
        await api(PATHS[part], { method: "PUT", body: JSON.stringify(now[part]) });
        Object.assign(done, { [part]: now[part] });
      } catch (e) {
        failed.push(...(part === "calendar" && problems(e)[0].includes("not available") ? ["That country or state isn’t known. Use the 2-letter codes."] : problems(e)).map((p) => `${NAMES[part]} not saved. ${p}`));
      }
    }
    setSaved(done); setErrors(failed); setSaving(false);
    if (!failed.length) setMessage("Saved. Trips are ranked with the new settings.");
    if (!same(done.calendar, saved.calendar)) loadHolidays().catch(() => {});
  };

  return (
    <div className="page">
      <h1>Settings</h1>
      <p className="text-muted">Each row shows what’s set now. Open one to change it, then press Save, which appears at the bottom.</p>
      {me?.email && <p className="hint [overflow-wrap:anywhere]">Signed in as {me.email}.</p>}
      <div className="rows mt-4.5">
        <Row id="days-off" title="Days off" open value={`${cal.country} holidays, ${cal.extra_days_off.length ? plural(cal.extra_days_off.length, "extra day") : "no extra days"}, ${worked || "none"} worked`}>
          <p className="mb-4 text-sm text-muted">Decides how many days off work a trip costs you.</p>
          <Choices label="Holidays in the next 4 months. Tap one you work.">
            {holidays.length ? holidays.map((h) => {
              const works = cal.worked_holidays.includes(h.date);
              return <Pill key={h.date} on={!works} onClick={() => setCal({ worked_holidays: works ? cal.worked_holidays.filter((x) => x !== h.date) : [...cal.worked_holidays, h.date].sort() })}>
                {monthDay(h.date)}, {h.name}{works && " (you work)"}</Pill>;
            }) : <span className="text-sm">None coming up.</span>}
          </Choices>
          <span className="label mt-4.5">My extra days off</span>
          <ValueChips type="date" label="My extra days off" values={cal.extra_days_off} onChange={(extra_days_off) => setCal({ extra_days_off })} />
          <div className="pair-grid mt-5">
            <Field label="Leaving after this costs no day off" hint="Leave blank to always count the day you fly.">
              <input type="time" className="input" value={cal.free_from?.slice(0, 5) ?? ""} onChange={(e) => setCal({ free_from: fullTime(e.target.value) })} />
            </Field>
            <Field label="Landing home before this costs no day off" hint="Leave blank to always count the day you land.">
              <input type="time" className="input" value={cal.back_by?.slice(0, 5) ?? ""} onChange={(e) => setCal({ back_by: fullTime(e.target.value) })} />
            </Field>
            <Field label="Country" hint="Two letters, like US. Its holidays show up after you save.">
              <input className="input" maxLength={2} value={cal.country} onChange={(e) => setCal({ country: e.target.value.toUpperCase() })} />
            </Field>
            <Field label="State, optional" hint="Adds state holidays.">
              <input className="input" maxLength={3} placeholder="e.g. GA" value={cal.subdiv ?? ""} onChange={(e) => setCal({ subdiv: e.target.value.toUpperCase() || null })} />
            </Field>
          </div>
        </Row>
        <Row title="New trips start with" value={`From ${d.home_airport ?? "anywhere"}, ${stopsRule(d.prefs.max_stops).toLowerCase()}${d.prefs.carry_on_required ? ", carry-on" : ""}`}>
          <div className="pair-grid">
            <Field label="Home airports" hint="One code, or several with commas."><input className="input" placeholder="e.g. JFK, LGA, EWR" value={d.home_airport ?? ""} onChange={(e) => setD({ home_airport: e.target.value.toUpperCase() || null })} /></Field>
            <Field label="Shortest time at the destination, in hours">
              <input type="number" min={0} className="input" placeholder="No minimum" value={d.prefs.min_hours_at_destination ?? ""} onChange={(e) => setPrefs({ min_hours_at_destination: e.target.value ? Number(e.target.value) : null })} />
            </Field>
            <Choices label="Stops">{["Nonstop", "Up to 1", "Up to 2"].map((l, n) => <Pill key={l} on={d.prefs.max_stops === n} onClick={() => setPrefs({ max_stops: n })}>{l}</Pill>)}</Choices>
            <Field label="Where you usually see prices" hint="Fills in the seller when you add a price you saw.">
              <input className="input" value={d.quote_seller ?? ""} onChange={(e) => setD({ quote_seller: e.target.value || null })} />
            </Field>
          </div>
          <div className="mt-4.5 grid gap-3">
            <Check checked={d.prefs.carry_on_required} onChange={(carry_on_required) => setPrefs({ carry_on_required })}>Fare must include a full-size carry-on</Check>
            <div>
              <span className="label">Search new trips automatically</span>
              <HowOften label="Search new trips automatically" monitor={d.monitor} onChange={(patch) => setD({ monitor: { ...d.monitor, ...patch } })} />
              {d.monitor.enabled && <p className="hint !mt-2.5">Runs {whenRuns(d.monitor)}.</p>}
            </div>
          </div>
        </Row>
        <Row title="How trips are ranked" value={`Day off ${exactMoney(d.prefs.pto_day_cost)}, extra day there ${exactMoney(d.prefs.extra_day_value)}`}>
          <div className="pair-grid">
            <Field label="A day off work costs me"><Dollars value={d.prefs.pto_day_cost} onChange={(v) => setPrefs({ pto_day_cost: v ?? 0 })} /></Field>
            <Field label="An extra day there is worth"><Dollars value={d.prefs.extra_day_value} onChange={(v) => setPrefs({ extra_day_value: v ?? 0 })} /></Field>
          </div>
          <p className="hint !mt-3">Used for new trips. Each trip can have its own.</p>
        </Row>
        {me?.role === "friend" && <Row title="SerpApi key" value={me.needs_key ? "Not added" : "Saved"}><p className="text-muted">Your own key pays for your searches. <Link href="/setup" className="underline">{me.needs_key ? "Add your key" : "Replace or delete it"}</Link></p></Row>}
        <Row title="Paid checks" value={`${grouped(Math.min(budget.own_limit ?? Infinity, plan ?? (budget.own_limit == null ? 250 : Infinity)))} a month, ${grouped(budget.reserve)} kept for you`}>
          <p className="mb-4 text-sm text-muted">{me?.role === "friend" ? "Every search uses your SerpApi plan. A flight search takes 1 each way or 2 for a round trip, and confirming a price with the airline takes 2 to 4." : "Searching is free. Confirming a price with the airline uses paid checks, because a paid service looks up who sells the flight. Each option takes 2 to 4."}</p>
          <div className="pair-grid">
            <Field label="Most paid checks a month" hint={plan != null ? `Your SerpApi plan allows ${grouped(plan)}. Leave blank to use all of it.` : "SerpApi hasn’t said what your plan allows yet. Until then, blank means 250, the free plan."}><input type="number" min={0} className="input" placeholder={`${plan ?? 250}`} value={budget.own_limit ?? ""} onChange={(e) => setBudget({ own_limit: e.target.value === "" ? null : Number(e.target.value) })} /></Field>
            <Field label="Kept for searches you start" hint="Automatic searches never use these."><input type="number" min={0} className="input" value={budget.reserve} onChange={(e) => setBudget({ reserve: Number(e.target.value) })} /></Field>
          </div>
        </Row>
        {me && mail && <EmailRow owner={me.role === "owner"} mail={mail} onChange={setMail} />}
        {me?.role === "owner" && <Discord configured={alerts} flights={!mail?.on} />}
        <ThemeRow />
        <Backup onImported={() => load(saved)} />
      </div>
      {unsaved > 0 ? (
        <div className="save-bar">
          {errors.length > 0 && <ul role="alert" className="w-full border-b border-line pb-2.5 font-medium">{errors.map((e, i) => <li key={i}>{e}</li>)}</ul>}
          <p className="font-medium">{plural(unsaved, "unsaved change")}</p>
          <div className="flex gap-2">
            <Button onClick={() => { setNow(saved); setErrors([]); }}>Discard</Button>
            <Button kind="go" disabled={saving} onClick={save}>{saving ? "Saving…" : "Save"}</Button>
          </div>
        </div>
      ) : <p role="status" className="mt-4 min-h-5 text-sm text-muted">{message}</p>}
    </div>
  );
}

/** The owner's Discord channel: problems, and flight alerts until their email is on. */
function Discord({ configured, flights }: { configured: boolean | null; flights: boolean }) {
  const [sent, setSent] = useState<{ text: string; error?: string } | null>(null);
  const test = () => {
    setSent({ text: "Sending…" });
    api("/api/alerts/test", { method: "POST" }).then(() => setSent({ text: "Sent. Check your Discord channel." })).catch((e) => setSent({ text: "That didn’t send.", error: problems(e)[0] }));
  };
  return (
    <Row title="App problems" value={configured ? "To Discord" : "Not set up"}>
      {configured ? <>
        <p className="text-muted">{flights ? "Flight alerts come here too, until you turn on email above. " : ""}You get a message, at most once a day for each problem, when a search fails, an email can’t be sent, a friend’s search fails or the backup fails.</p>
        <div className="mt-3 flex flex-wrap items-center gap-2.5"><Button onClick={test}>Send a test alert</Button><span role="status" className="text-sm">{sent?.text}</span></div>
        {sent?.error && <Technical className="mt-1.5" lines={[sent.error]} />}
      </> : <>
        <p className="text-muted">In Discord, open the channel’s settings, then Integrations, Webhooks, New Webhook, and copy its address. Then save it with this name and restart FlightLens. The README says where:</p>
        <code className="mt-2 block break-words font-mono text-sm">DISCORD_WEBHOOK_URL</code>
      </>}
    </Row>
  );
}

/** Flight alerts by email. Turning them on or off is saved right away. Only the owner says where theirs go. */
function EmailRow({ owner, mail, onChange }: { owner: boolean; mail: EmailAlerts; onChange: (mail: EmailAlerts) => void }) {
  const [note, setNote] = useState<string | null>(null), [busy, setBusy] = useState(false), [to, setTo] = useState(mail.to ?? "");
  const run = (work: Promise<unknown>, doing: string, done: string) => {
    setBusy(true); setNote(doing);
    work.then(() => setNote(done)).catch((e) => setNote(problems(e)[0])).finally(() => setBusy(false));
  };
  const save = (on: boolean, done: string) => run(api<EmailAlerts>("/api/alerts/email", { method: "PUT", body: JSON.stringify(owner && on ? { on, to } : { on }) }).then((m) => { onChange(m); forgetMe(); }), "Saving…", done);
  if (!mail.available && !mail.on) return <Row title="Flight alerts" value={owner ? "To Discord" : "Not available yet"}><p className="text-muted">{owner ? "To get them by email, set up Resend on the server. The README says how." : "Alerts can’t be sent to you yet. Your trips and prices are always here."}</p></Row>;
  return (
    <Row title="Flight alerts" value={!mail.on ? owner ? "To Discord" : "Off" : mail.available ? "By email" : "On, but can’t be sent right now"}>
      {owner && <form className="mb-3.5 flex max-w-md flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); if (!busy) save(true, "Saved. Flight alerts go to this address."); }}>
        <div className="min-w-0 flex-1"><Field label="Send them to"><input type="email" required className="input" autoComplete="off" value={to} onChange={(e) => setTo(e.target.value)} /></Field></div>
        {to.trim() !== (mail.to ?? "") && mail.on && <Button type="submit" disabled={busy}>Save address</Button>}
      </form>}
      <Check checked={mail.on} onChange={(on) => !busy && save(on, on ? "Turned on." : "Turned off.")} hint={`${mail.to && !owner ? `Sent to ${mail.to}, when` : "When"} an airline price beats your best price or reaches your target${owner ? ", or a watched flight drops. While this is off, they go to Discord." : ", and once a day if a search fails."} You can leave a trip out on its form.`}>Email me when a price drops</Check>
      {!owner && <p className="mt-3 text-sm text-muted">A service called Resend delivers these emails. FlightLens’s owner has the account there, so they could see what’s in them, including your trips.</p>}
      <div className="mt-3 flex flex-wrap items-center gap-2.5">
        {mail.on && mail.available && <Button disabled={busy} onClick={() => run(api("/api/alerts/test?by=email", { method: "POST" }), "Sending…", "Sent. Check your inbox, and your spam folder.")}>Send a test email</Button>}
        <span role="status" className="text-sm">{note}</span>
      </div>
    </Row>
  );
}

function ThemeRow() {
  const theme = useTheme();
  return (
    <Row title="Theme" value={THEMES.find(([t]) => t === theme)?.[1]}>
      <p className="mb-3 text-sm text-muted">System uses Day or Night, like your computer. This changes right away.</p>
      <div role="group" aria-label="Theme" className="flex flex-wrap gap-2">{THEMES.map(([value, name]) => <Pill key={value} on={theme === value} onClick={() => chooseTheme(value)}>{name}</Pill>)}</div>
    </Row>
  );
}

function Backup({ onImported }: { onImported: () => void }) {
  const file = useRef<HTMLInputElement>(null);
  const [message, setMessage] = useState<{ text: string; error?: string } | null>(null);
  const download = async () => {
    try {
      const bundle = await api<object>("/api/export");
      const url = URL.createObjectURL(new Blob([JSON.stringify(bundle, null, 2)], { type: "application/json" }));
      Object.assign(document.createElement("a"), { href: url, download: `flightlens-export-${new Date().toISOString().slice(0, 10)}.json` }).click();
      URL.revokeObjectURL(url);
      setMessage({ text: "Exported." });
    } catch (e) { setMessage({ text: "The export didn’t work.", error: problems(e)[0] }); }
  };
  const upload = async (input: HTMLInputElement) => {
    const f = input.files?.[0];
    if (!f) return;
    try {
      const r = await api<{ trips: number; settings: number }>("/api/import", { method: "POST", body: await f.text() });
      setMessage({ text: `Imported ${plural(r.trips, "trip")} and ${plural(r.settings, "setting")}.` });
      onImported();
    } catch (e) { setMessage({ text: "That file wasn’t imported.", error: problems(e).join("; ") }); }
    input.value = ""; // so the same file can be picked again
  };
  return (
    <Row title="Backup" value="Export or import">
      <p className="text-muted">The file holds your trips and settings, so keep it private. Importing updates trips with the same name.</p>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <Button onClick={download}>Export</Button>
        <Button onClick={() => file.current?.click()}>Import</Button>
        <input ref={file} type="file" accept=".json,application/json" className="hidden" onChange={(e) => upload(e.target)} />
        <span role="status" className="text-sm">{message?.text}</span>
      </div>
      {message?.error && <Technical className="mt-1.5" lines={[message.error]} />}
    </Row>
  );
}
