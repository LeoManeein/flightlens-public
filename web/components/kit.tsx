"use client";
import { airlineName, isAirlineCode, sellersOf } from "@/lib/airlines";
import { money } from "@/lib/format";
import { TAILS } from "@/lib/tails";

export function Button({ kind = "", className = "", ...props }: { kind?: "" | "go" | "ink" } & React.ComponentProps<"button">) {
  return <button type="button" {...props} className={`btn ${kind} ${className}`} />;
}

export function Pill({ on, className = "", ...props }: { on: boolean } & React.ComponentProps<"button">) {
  return <button type="button" aria-pressed={on} {...props} className={`pill ${className}`} />;
}

/** A labelled row of buttons. */
export function Choices({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div role="group" aria-label={label}>
      <span className="label">{label}</span>
      <div className="flex flex-wrap gap-2">{children}</div>
    </div>
  );
}

export function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <span className="label">{label}</span>
      {children}
      {hint && <span className="hint block">{hint}</span>}
    </label>
  );
}

/** A row that shows its current value and opens. */
export function Row({ title, value, children, ...props }: { title: string; value: React.ReactNode } & React.ComponentProps<"details">) {
  return (
    <details {...props} className="row-item">
      <summary><b>{title}</b><span>{value}</span></summary>
      <div>{children}</div>
    </details>
  );
}

export function Technical({ lines, className = "" }: { lines: string[]; className?: string }) {
  if (!lines.length) return null;
  return (
    <details className={`tech ${className}`}>
      <summary>Technical details</summary>
      {lines.map((l, i) => <code key={i}>{l}</code>)}
    </details>
  );
}

/** A price whose digits flip only where they change: a digit that stays the same keeps its key, so it isn't redrawn. */
export function FlipPrice({ value, failed = true, className = "" }: { value: number | null | undefined; failed?: boolean; className?: string }) {
  if (value == null && !failed) return <span className="text-2xl font-medium tracking-tight">No price yet</span>;
  const text = value != null ? money(value) : "$ ?";
  return (
    <span className={`num ${className}`}>
      <span className="sr-only">{value == null ? "Price unknown" : text}</span>
      <span aria-hidden>{[...text].map((c, i) => <span key={`${text.length - i}${c}`} className="digit">{c === " " ? "\u00a0" : c}</span>)}</span>
    </span>
  );
}

/** Tail logos for airline codes, or the code itself when there is no logo. Always shown beside the airline's name. */
export function Tails({ codes }: { codes: string[] }) {
  const known = sellersOf(codes).filter(isAirlineCode);
  if (!known.length) return null;
  return (
    <span className="tails" aria-hidden>
      {known.map((c) => TAILS.has(c)
        ? <img key={c} className="tail" src={`/airlines/${c}.svg`} alt="" width={26} height={20} />
        : <span key={c} className="tail-code">{c}</span>)}
    </span>
  );
}

export function Airlines({ codes }: { codes: string[] }) {
  return <><Tails codes={codes} />{sellersOf(codes).map(airlineName).join(", ")}</>;
}
