"use client";
import { money, when } from "@/lib/format";

type Run = { id: number; started_at: string; best_price: number | null; best_verified: number | null };

/** Best price per search run: search price (gray) vs airline-direct (green), with the target line. */
export function HistoryChart({ runs, target }: { runs: Run[]; target: number | null }) {
  const W = 520, H = 170, P = { l: 48, r: 10, t: 10, b: 22 };
  const vals = runs.flatMap((r) => [r.best_price, r.best_verified]).filter((v): v is number => v != null);
  if (target != null) vals.push(target);
  if (!vals.length) return <p className="text-sm text-slate-500">No prices yet.</p>;
  const lo = Math.min(...vals) * 0.95, hi = Math.max(...vals) * 1.05;
  const x = (i: number) => P.l + (runs.length === 1 ? (W - P.l - P.r) / 2 : (i * (W - P.l - P.r)) / (runs.length - 1));
  const y = (v: number) => P.t + (1 - (v - lo) / (hi - lo || 1)) * (H - P.t - P.b);
  const line = (key: "best_price" | "best_verified") =>
    runs.map((r, i) => (r[key] == null ? null : `${x(i)},${y(r[key] as number)}`)).filter(Boolean).join(" ");
  const ticks = [lo, (lo + hi) / 2, hi];
  return (
    <figure>
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full" role="img" aria-label="Best price per search run">
        {ticks.map((t) => (
          <g key={t}>
            <line x1={P.l} x2={W - P.r} y1={y(t)} y2={y(t)} className="stroke-slate-200 dark:stroke-slate-800" />
            <text x={P.l - 6} y={y(t) + 4} textAnchor="end" className="fill-slate-500 text-[10px]">{money(t)}</text>
          </g>
        ))}
        {target != null && (
          <line x1={P.l} x2={W - P.r} y1={y(target)} y2={y(target)} strokeDasharray="4 3" className="stroke-sky-500" />
        )}
        <polyline points={line("best_price")} fill="none" strokeWidth={2} className="stroke-slate-400" />
        <polyline points={line("best_verified")} fill="none" strokeWidth={2} className="stroke-emerald-500" />
        {runs.map((r, i) => (
          <g key={r.id}>
            {r.best_price != null && <circle cx={x(i)} cy={y(r.best_price)} r={3} className="fill-slate-400"><title>{`${when(r.started_at)}: search ${money(r.best_price)}`}</title></circle>}
            {r.best_verified != null && <circle cx={x(i)} cy={y(r.best_verified)} r={3.5} className="fill-emerald-500"><title>{`${when(r.started_at)}: airline-direct ${money(r.best_verified)}`}</title></circle>}
          </g>
        ))}
        <text x={P.l} y={H - 4} className="fill-slate-500 text-[10px]">{when(runs[0].started_at)}</text>
        <text x={W - P.r} y={H - 4} textAnchor="end" className="fill-slate-500 text-[10px]">{when(runs[runs.length - 1].started_at)}</text>
      </svg>
      <figcaption className="flex gap-4 text-xs text-slate-500">
        <span><span className="text-slate-400">●</span> best search price</span>
        <span><span className="text-emerald-500">●</span> best airline-direct</span>
        {target != null && <span><span className="text-sky-500">- -</span> target</span>}
      </figcaption>
    </figure>
  );
}
