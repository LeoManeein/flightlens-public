"use client";
import { useCallback, useState } from "react";
import { ApiError, Itinerary, Job, startJob, waitForJob } from "@/lib/api";
import { day, dur, hm } from "@/lib/format";

export function Card({ title, actions, children, className = "" }: {
  title?: React.ReactNode; actions?: React.ReactNode; children: React.ReactNode; className?: string;
}) {
  return (
    <section className={`rounded-xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-800 dark:bg-slate-900 ${className}`}>
      {(title || actions) && (
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          {title && <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-500">{title}</h2>}
          {actions && <div className="flex flex-wrap gap-2">{actions}</div>}
        </div>
      )}
      {children}
    </section>
  );
}

const TONES = {
  green: "bg-emerald-100 text-emerald-800 dark:bg-emerald-900/40 dark:text-emerald-300",
  yellow: "bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-300",
  red: "bg-rose-100 text-rose-800 dark:bg-rose-900/40 dark:text-rose-300",
  blue: "bg-sky-100 text-sky-800 dark:bg-sky-900/40 dark:text-sky-300",
  gray: "bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-300",
} as const;
export type Tone = keyof typeof TONES;

export function Badge({ tone = "gray", children, title }: { tone?: Tone; children: React.ReactNode; title?: string }) {
  return <span title={title} className={`inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium ${TONES[tone]}`}>{children}</span>;
}

const STATUS: Record<string, [Tone, string]> = {
  ok: ["green", "ok"], partial: ["yellow", "partial"], failed: ["red", "failed"], skipped: ["gray", "skipped"],
  running: ["blue", "running…"], source_error: ["red", "source error — unknown"], no_match: ["gray", "nothing meets rules"],
  no_results: ["gray", "no flights"], verified: ["green", "airline-direct ✓"], not_found: ["gray", "flights not found"],
  no_qualifying_fare: ["yellow", "no airline fare w/ carry-on"],
};
export function Status({ value }: { value: string }) {
  const [tone, label] = STATUS[value] ?? ["gray", value];
  return <Badge tone={tone}>{label}</Badge>;
}

export function Bag({ value }: { value?: string }) {
  if (value === "included") return <Badge tone="green" title="Carry-on included">bag ✓</Badge>;
  if (value === "excluded") return <Badge tone="red" title="Lowest fare excludes a carry-on">bag ✗</Badge>;
  return <Badge tone="yellow" title="Carry-on unknown — verify">bag ?</Badge>;
}

export function Button({ children, onClick, variant = "primary", disabled, type = "button", title }: {
  children: React.ReactNode; onClick?: () => void; variant?: "primary" | "secondary" | "danger"; disabled?: boolean;
  type?: "button" | "submit"; title?: string;
}) {
  const styles = {
    primary: "bg-sky-600 text-white hover:bg-sky-700",
    secondary: "border border-slate-300 bg-white text-slate-700 hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700",
    danger: "bg-rose-600 text-white hover:bg-rose-700",
  }[variant];
  return (
    <button type={type} title={title} onClick={onClick} disabled={disabled}
      className={`rounded-lg px-3 py-1.5 text-sm font-medium transition disabled:cursor-not-allowed disabled:opacity-50 ${styles}`}>
      {children}
    </button>
  );
}

export function ItineraryLine({ it }: { it: Itinerary }) {
  const nextDay = it.arrive.slice(0, 10) > it.depart.slice(0, 10);
  return (
    <div className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5 text-sm">
      <span className="w-24 shrink-0 text-slate-500">{day(it.depart)}</span>
      <span className="num font-medium">
        {it.origin} {hm(it.depart)} → {it.destination} {hm(it.arrive)}{nextDay && <sup className="text-rose-600"> +1</sup>}
      </span>
      <span className="text-slate-500">
        {it.stops === 0 ? "nonstop" : `${it.stops} stop · ${it.via.join("/")}`} · {dur(it.duration_min)}
      </span>
      <span className="font-mono text-xs text-slate-400">{it.flights.join(" ")}</span>
    </div>
  );
}

/** Start a job and poll it until done. */
export function useJob(onDone?: (j: Job) => void) {
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState<string | null>(null);
  const run = useCallback(async (trip: string, kind: "search" | "verify" | "track", extra = {}) => {
    setError(null);
    try {
      const j = await startJob(trip, kind, extra);
      setJob(j);
      const done = await waitForJob(j.id, setJob);
      onDone?.(done);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    }
  }, [onDone]);
  return { job, error, run, busy: job?.status === "running" };
}

const WORKING: Record<string, string> = {
  search: "searching Google Flights (free)…",
  verify: "checking sellers via SerpApi…",
  track: "searching Google Flights, then checking sellers…",
};

export function JobBanner({ job, error }: { job: Job | null; error: string | null }) {
  if (error) return <p className="rounded-lg bg-rose-50 p-2 text-sm text-rose-700 dark:bg-rose-950 dark:text-rose-300">{error}</p>;
  if (!job) return null;
  return (
    <div className="flex flex-wrap items-center gap-2 rounded-lg bg-slate-100 p-2 text-sm dark:bg-slate-800">
      <Status value={job.status} />
      <span className="font-medium">{job.job}</span>
      <span className="text-slate-600 dark:text-slate-300">{job.detail ?? WORKING[job.job] ?? "working…"}</span>
    </div>
  );
}

export const inputCls = "w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-sm dark:border-slate-700 dark:bg-slate-800";

export function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="block text-sm">
      <span className="mb-1 block font-medium text-slate-700 dark:text-slate-300">{label}</span>
      {children}
      {hint && <span className="mt-1 block text-xs text-slate-500">{hint}</span>}
    </label>
  );
}

/** Google Flights booking page for exact flights: lists every seller (airline + agencies) with a Continue button. */
export function BookLinks({ links, compact = false }: { links?: { label: string; url: string }[]; compact?: boolean }) {
  if (!links?.length) return null;
  return (
    <span className="inline-flex flex-wrap gap-x-3 gap-y-1">
      {links.map((l) => (
        <a key={l.url} href={l.url} target="_blank" rel="noopener noreferrer" title={`Open ${l.label} on Google Flights — choose the airline to book direct`}
          className="text-xs font-medium text-sky-600 hover:underline" onClick={(e) => e.stopPropagation()}>
          {compact ? "sellers ↗" : `${links.length > 1 ? l.label.split(" (")[0] : "View sellers & book"} ↗`}
        </a>
      ))}
    </span>
  );
}
