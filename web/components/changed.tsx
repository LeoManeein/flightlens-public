"use client";
import { createContext, useContext } from "react";
import { Pill } from "@/components/kit";
import { Change, label, show } from "@/lib/trip-fields";

/** What the assistant's latest answer changed in the form, minus anything undone or edited since. */
export const ChangesContext = createContext<Change[]>([]);

/** Wraps a form input: highlights it and says what it was while its value comes from the latest answer. */
export function Changed({ field, className = "", children }: { field: string; className?: string; children: React.ReactNode }) {
  const change = useContext(ChangesContext).find((c) => c.field === field);
  return (
    <div data-field={field} className={`scroll-my-24 ${change ? "changed" : ""} ${className}`}>
      {children}
      {change && <p className="rise mt-1 break-words text-sm font-medium text-hot">Updated, was {show(field, change.from)}</p>}
    </div>
  );
}

/** Scroll to a field and pulse it, opening the section it is in. A field that isn't shown right now falls back
 *  to what hides it: the date type, the list of stops, or how often it searches. */
export function jumpTo(field: string) {
  // Two frames: on a phone the chat has to close before the form can scroll.
  requestAnimationFrame(() => requestAnimationFrame(() => {
    const find = (name: string) => document.querySelector<HTMLElement>(`[data-field="${name}"]`);
    const el = find(field) ?? (field.startsWith("monitor.") ? find("monitor.enabled") : field.startsWith("tour") ? find("tour") ?? find("destination") : find("date_mode"));
    if (!el) return;
    for (let d = el.closest("details"); d; d = d.parentElement?.closest("details") ?? null) d.open = true;
    const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
    el.scrollIntoView({ block: "center", behavior: calm ? "auto" : "smooth" });
    const accent = getComputedStyle(el).getPropertyValue("--accent");
    const ring = (px: number, color: string) => ({ boxShadow: `0 0 0 ${px}px ${color}` });
    el.animate([ring(4, "transparent"), ring(9, accent), ring(4, "transparent")], { duration: 1100, delay: calm ? 0 : 250 });
  }));
}

/** Shown above the form while the chat is closed: the same changes, one click from each field. */
export function ChangeStrip({ changes, onClear }: { changes: Change[]; onClear: () => void }) {
  if (!changes.length) return null;
  return (
    <div className="rise mt-3 flex flex-wrap items-center gap-2 text-sm">
      <span className="font-medium text-hot">Changed by your last message</span>
      {changes.map((c) => <Pill key={c.field} on={false} aria-pressed={undefined} className="!py-1" onClick={() => jumpTo(c.field)}>{label(c.field)}</Pill>)}
      <button type="button" onClick={onClear} className="link text-muted">Clear highlights</button>
    </div>
  );
}
