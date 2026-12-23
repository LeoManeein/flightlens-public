"use client";
import { Budget } from "@/lib/api";

export function BudgetMeter({ b }: { b: Budget }) {
  const pct = (n: number) => `${Math.min(100, (n / Math.max(1, b.cap)) * 100)}%`;
  return (
    <div className="space-y-2 text-sm">
      <div className="num text-2xl font-semibold">{b.remaining}<span className="text-base font-normal text-slate-500"> / {b.cap} left</span></div>
      <div className="relative h-2.5 overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800">
        <div className="h-full bg-sky-600" style={{ width: pct(b.used) }} />
        <div className="absolute inset-y-0 right-0 bg-amber-400/60" style={{ width: pct(b.reserve) }} title="reserved for manual checks" />
      </div>
      <div className="text-xs text-slate-500">
        {b.used} used in {b.month} · {b.reserve} reserved for manual checks · scheduled runs get {b.per_run_allowance} call(s) each
        ({b.runs_left} runs left this month)
      </div>
      {!b.key_configured && <p className="text-xs text-rose-600">SERPAPI_API_KEY not set — seller checks disabled.</p>}
    </div>
  );
}
