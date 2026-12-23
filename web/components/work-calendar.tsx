"use client";
import { useEffect, useState } from "react";
import { Button, Card, Field, inputCls } from "@/components/ui";
import { api, ApiError, WorkCalendar } from "@/lib/api";
import { day } from "@/lib/format";

const list = (s: string) => s.split(",").map((x) => x.trim()).filter(Boolean);

/** Public holidays + personal days off, used to count PTO and find long weekends. */
export function WorkCalendarCard() {
  const [cal, setCal] = useState<WorkCalendar | null>(null);
  const [upcoming, setUpcoming] = useState<{ date: string; name: string }[]>([]);
  const [msg, setMsg] = useState<string | null>(null);
  const load = () => api<{ calendar: WorkCalendar; upcoming: { date: string; name: string }[] }>("/api/settings/calendar")
    .then((r) => { setCal(r.calendar); setUpcoming(r.upcoming); });
  useEffect(() => { load(); }, []);
  if (!cal) return null;
  const save = () => api("/api/settings/calendar", { method: "PUT", body: JSON.stringify(cal) })
    .then(() => { setMsg("saved — results re-rank immediately"); load(); })
    .catch((e) => setMsg(e instanceof ApiError ? e.message : String(e)));
  return (
    <Card title="Work calendar (PTO counting)">
      <div className="grid gap-3 md:grid-cols-4">
        <Field label="Country" hint="public holidays, e.g. US"><input className={inputCls} value={cal.country} onChange={(e) => setCal({ ...cal, country: e.target.value.toUpperCase() })} /></Field>
        <Field label="State (optional)" hint="adds state holidays, e.g. GA"><input className={inputCls} value={cal.subdiv ?? ""} onChange={(e) => setCal({ ...cal, subdiv: e.target.value.toUpperCase() || null })} /></Field>
        <Field label="Extra days off" hint="company holidays, booked PTO — YYYY-MM-DD, comma-separated">
          <input className={inputCls} value={cal.extra_days_off.join(", ")} onChange={(e) => setCal({ ...cal, extra_days_off: list(e.target.value) })} />
        </Field>
        <Field label="Holidays you work" hint="public holidays that aren’t off for you">
          <input className={inputCls} value={cal.worked_holidays.join(", ")} onChange={(e) => setCal({ ...cal, worked_holidays: list(e.target.value) })} />
        </Field>
      </div>
      <div className="mt-3 flex flex-wrap items-center gap-3">
        <Button onClick={save}>Save calendar</Button>
        {msg && <span className="text-xs text-slate-500">{msg}</span>}
      </div>
      <div className="mt-3 text-xs text-slate-500">
        Next days off: {upcoming.length ? upcoming.map((u) => `${day(u.date)} ${u.name}`).join(" · ") : "none in the next 4 months"}
      </div>
    </Card>
  );
}
