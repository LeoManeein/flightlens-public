"use client";
import { useContext, useId, useState } from "react";
import { ChangesContext } from "@/components/changed";
import { Button } from "@/components/kit";
import { AIRLINE_NAMES, airlineCode, airlineName } from "@/lib/airlines";
import { clock, day } from "@/lib/format";

export function Check({ checked, disabled, onChange, hint, children }: { checked: boolean; disabled?: boolean; onChange: (on: boolean) => void; hint?: string; children: React.ReactNode }) {
  return (
    <label className="check">
      <input type="checkbox" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <span>{children}{hint && <span className="hint block !mt-0.5">{hint}</span>}</span>
    </label>
  );
}

export function Switch({ label, checked, onChange }: { label: string; checked: boolean; onChange: (on: boolean) => void }) {
  return <button type="button" role="switch" aria-checked={checked} aria-label={label} onClick={() => onChange(!checked)} className="switch" />;
}

/** A row that shows its current value. Opens by itself when the assistant changes something inside. */
export function Section({ title, value, fields, children }: { title: string; value: string; fields: string[]; children: React.ReactNode }) {
  const changed = useContext(ChangesContext).map((c) => c.field).filter((f) => fields.includes(f)).join();
  const [open, setOpen] = useState(false);
  const [seen, setSeen] = useState("");
  if (changed !== seen) {
    setSeen(changed);
    if (changed) setOpen(true);
  }
  return (
    <details open={open} onToggle={(e) => setOpen(e.currentTarget.open)} className="row-item">
      <summary><b>{title}</b><span>{value}</span></summary>
      <div>{children}</div>
    </details>
  );
}

export function Dollars({ value, placeholder, onChange }: { value: number | null; placeholder?: string; onChange: (v: number | null) => void }) {
  return (
    <span className="relative block">
      <span aria-hidden className="absolute left-3 top-1/2 -translate-y-1/2 text-muted">$</span>
      <input type="number" min={0} placeholder={placeholder} className="input !pl-6" value={value ?? ""} onChange={(e) => onChange(e.target.value ? Number(e.target.value) : null)} />
    </span>
  );
}

/** As the server stores it, so equal times compare equal. */
export const fullTime = (s: string | null) => (s?.length === 5 ? `${s}:00` : s || null);

/** The year too when the date is far off, so a mistyped year shows. */
const chipDate = (iso: string) => day(iso) + (Math.abs(Date.parse(iso) - Date.now()) > 300 * 864e5 ? `, ${iso.slice(0, 4)}` : "");

/** Dates or times as chips, with a box to add one. What is typed is added on Enter, on Add, or when the box is left. */
export function ValueChips({ type, label, values, onChange }: { type: "date" | "time"; label: string; values: string[]; onChange: (v: string[]) => void }) {
  const [draft, setDraft] = useState("");
  const text = (v: string) => (type === "time" ? clock(v) : chipDate(v));
  const add = () => {
    if (!draft || (type === "date" && draft < "2000")) return;
    if (!values.some((v) => v.slice(0, type === "time" ? 5 : 10) === draft)) onChange([...values.filter(Boolean), draft].sort());
    setDraft("");
  };
  return (
    <div role="group" aria-label={label} className="flex flex-wrap items-center gap-2">
      {values.map((v, i) => v && (
        <span key={v + i} className="chip">{text(v)}<Remove label={`Remove ${text(v)}`} onClick={() => onChange(values.filter((_, j) => j !== i))} /></span>
      ))}
      <span className="flex gap-2">
        <input type={type} aria-label={`${label}: add a ${type}`} className="input !min-h-9 !w-auto" value={draft} onChange={(e) => setDraft(e.target.value)} onBlur={add}
          onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); add(); } }} />
        <Button className="!py-1.5" disabled={!draft} onClick={add}>Add</Button>
      </span>
    </div>
  );
}

export function Remove({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <button type="button" aria-label={label} title={label} onClick={onClick} className="remove">
      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth={2.25} strokeLinecap="round" aria-hidden><path d="M6 6l12 12M18 6L6 18" /></svg>
    </button>
  );
}

/** Airlines by name or code, stored as the 2-character codes the search compares. */
export function AirlineChips({ label, codes, placeholder, hint, onChange }: { label: string; codes: string[]; placeholder: string; hint: string; onChange: (codes: string[]) => void }) {
  const [text, setText] = useState("");
  const [unknown, setUnknown] = useState<string | null>(null);
  const id = useId();
  const add = (typed: string) => {
    const parts = typed.split(",").map((s) => s.trim()).filter(Boolean);
    const missed = parts.filter((p) => !airlineCode(p));
    onChange([...new Set([...codes, ...parts.map(airlineCode).filter((c) => c !== null)])]);
    setText(missed.join(", "));
    setUnknown(missed.length ? missed.join(", ") : null);
  };
  return (
    <div>
      <label htmlFor={id} className="label">{label}</label>
      <div className="flex flex-wrap items-center gap-2">
        {codes.map((c) => (
          <span key={c} className="chip">{airlineName(c)}<Remove label={`${label}: remove ${airlineName(c)}`} onClick={() => onChange(codes.filter((x) => x !== c))} /></span>
        ))}
        <input id={id} list={`${id}-names`} className="input !w-auto min-w-32 flex-1" placeholder={codes.length ? "Add another" : placeholder} value={text}
          onChange={(e) => { setUnknown(null); if (AIRLINE_NAMES.includes(e.target.value)) add(e.target.value); else setText(e.target.value); }}
          onKeyDown={(e) => { if (e.key === "Enter" || e.key === ",") { e.preventDefault(); add(text); } }}
          onBlur={() => text && add(text)} />
        <datalist id={`${id}-names`}>{AIRLINE_NAMES.map((n) => <option key={n} value={n} />)}</datalist>
      </div>
      <p className="hint">{hint}</p>
      {unknown && <p role="alert" className="mt-1.5 text-sm font-medium">Not added: {unknown}. Try the airline’s 2-character code.</p>}
    </div>
  );
}
