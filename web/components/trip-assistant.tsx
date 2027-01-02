"use client";
import { RefObject, useEffect, useLayoutEffect, useRef, useState } from "react";
import { jumpTo } from "@/components/changed";
import { Button, Pill } from "@/components/kit";
import { Mood, Sun } from "@/components/sun";
import { api, ApiError, Tour } from "@/lib/api";
import { plural } from "@/lib/format";
import { Change, FormState, getField, inForm, label, putField, same, show, withTimes } from "@/lib/trip-fields";

type Answer = { left_percent: number | null; reply: string; changes: Record<string, unknown>; rejected: { field: string; reason: string }[]; suggestions: string[] };
type Message = { role: "user" | "assistant"; content: string; filled?: Change[]; kept?: string[]; rejected?: string[]; suggestions?: string[] };

// An example goes in the box to edit first (Tab takes the one shown there); the prompts are sent as they are.
const EXAMPLES = [
  { title: "A long weekend", text: "Long weekend in Denver in March, leaving Friday after work and back Sunday or Monday, nonstop, under $300" },
  { title: "Several stops", text: "Denver for 3 nights, then Seattle for 2, leaving the first Friday in May after work" },
];
const EDIT = "Make it nonstop only, and leave after 5 PM on the way out";

/** What to offer for the trip in the form, leaving out what it already does. */
function prompts({ tour, destination, prefs, outbound }: FormState): string[] {
  const timed = [outbound.depart_between, outbound.arrive_between].some((w) => w?.start || w?.end);
  const offers: [string, boolean][] = tour ? [
    ["Any order, if it’s cheaper", !tour.any_order && !tour.places.some((p) => p.day)],
    ["No overnight flights", ![tour.there, tour.between, tour.home].every((leg) => leg?.arrive_same_day)],
    ["Stay longer somewhere", true],
  ] : [
    ["Nonstop only", !!destination && prefs.max_stops > 0],
    ["Leave after 5 PM", !!destination && !timed],
    ["Add another stop", !!destination],
  ];
  return [...offers.filter(([, on]) => on).map(([text]) => text), "How do you pick the best flights?"];
}
const dateFields = ["date_mode", "dates.start", "dates.end", "dates.patterns", "dates.pairs", "dates.flex.one_way", "dates.flex.nights", "dates.flex.months", "dates.flex.leave_on", "dates.flex.home_on", "dates.flex.skip_weeks", "dates.flex.around"];

const SUNSET = 240;  // ms, as in globals.css

/** The way into the chat, beside the form's title. It keeps its place while the chat is open, so the form doesn't move up.
 *  `back`: the chat was closed, so the sun comes up here again. */
export function Invitation({ editing, open, back, onOpen }: { editing: boolean; open: boolean; back: boolean; onOpen: () => void }) {
  const button = useRef<HTMLButtonElement>(null);
  useEffect(() => { if (back) button.current?.focus({ preventScroll: true }); }, [back]);
  return (
    <button ref={button} type="button" className="invitation" inert={open} onClick={onOpen}>
      <Sun size={36} rising={back} />
      <span>
        <span className="block font-medium">{editing ? "Tell me what to change" : "Tell me about your trip"}</span>
        <span className="block text-sm text-muted">Fill in with AI</span>
      </span>
    </button>
  );
}

/** Chat beside the trip form. The form owns the state: it is read fresh for every message, answers are
 *  merged into what is on screen when they arrive, and a field edited in the meantime keeps the edit. */
export function TripAssistant({ open, onClose, form, live, editing, ready, left, onLeft, onAnswer, onUndo }: {
  open: boolean; onClose: () => void; form: FormState; live: RefObject<FormState | null>; editing: string | null;
  ready: boolean;  // nothing required is missing, so offer the way to the Save button
  left: number | null;  // percent of a friend's month still unused; null for the owner, who has no limit
  onLeft: (left: number | null) => void;
  onAnswer: (f: FormState, changes: Change[]) => void; onUndo: (f: FormState) => void;
}) {
  const [messages, setMessages] = useState<Message[]>([]);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  // A message that got no answer: why (null when the user stopped it), and its text so it can be sent again.
  const [unsent, setUnsent] = useState<{ why: string | null; message: string } | null>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const request = useRef<AbortController | null>(null);

  // Follow the chat, but never scroll past the start of an answer.
  useEffect(() => {
    const box = scroller.current;
    if (!box) return;
    const answer = messages.at(-1)?.role === "assistant" && !unsent ? box.querySelector("[data-last]") : null;
    const start = answer ? box.scrollTop + answer.getBoundingClientRect().top - box.getBoundingClientRect().top - 12 : Infinity;
    box.scrollTo({ top: Math.min(start, box.scrollHeight) });
  }, [messages, busy, unsent]);
  useEffect(() => { if (open) input.current?.focus({ preventScroll: true }); }, [open]);

  // The box grows with its text (or the example) and scrolls only once it reaches its max height.
  useLayoutEffect(() => {
    const box = input.current;
    if (!box || !open) return;
    box.style.height = "auto";
    box.style.height = `${box.scrollHeight + box.offsetHeight - box.clientHeight}px`;
  }, [text, open, messages.length]);

  const out = left === 0;
  const example = messages.length ? null : editing ? EDIT : EXAMPLES[0].text;
  const offered = prompts(form);
  const fill = (words: string) => { setText(words); input.current?.focus(); };
  const [closing, setClosing] = useState(false);
  useEffect(() => {
    if (!closing) return;
    const t = setTimeout(() => { setClosing(false); onClose(); }, SUNSET);
    return () => clearTimeout(t);
  }, [closing, onClose]);
  const close = () => { if (matchMedia("(prefers-reduced-motion: reduce)").matches) onClose(); else setClosing(true); };
  const goTo = (field: string) => {
    if (!matchMedia("(min-width: 64rem)").matches) close();  // on a phone the chat covers the form
    jumpTo(field);
  };

  const send = async (message = text) => {
    const content = message.trim();
    const sent = live.current;
    if (!content || busy || out || !sent) return;
    const history: Message[] = [...messages, { role: "user", content }];
    setMessages(history); if (message === text) setText(""); setUnsent(null); setBusy(true);
    const abort = request.current = new AbortController();
    try {
      const recent = history.slice(-31);  // always odd, so it starts and ends with the user
      const a = await api<Answer>("/api/trip-assistant", {
        method: "POST", signal: abort.signal,
        body: JSON.stringify({ form: sent, editing, messages: recent.map((m) => ({ role: m.role, content: (m.content || "OK").slice(0, 4000),
          replaced: Object.fromEntries((m.filled ?? []).map((c) => [c.field, c.from ?? null])) })) }),
      });
      onLeft(a.left_percent);
      const now = live.current ?? sent;
      const wouldSwitchMode = a.changes.date_mode !== undefined && a.changes.date_mode !== now.date_mode;
      const keepDates = now.date_mode !== sent.date_mode || (wouldSwitchMode && !same(now.dates, sent.dates));
      const keepStops = !now.tour !== !sent.tour;  // stops were added or removed by hand meanwhile, and the answer is about the form before that
      const filled: Change[] = [], kept: string[] = [];
      let next = now;
      for (const [field, sentValue] of Object.entries(a.changes)) {
        const value = field === "tour" && sentValue ? withTimes(sentValue as Tour) : sentValue;
        const from = getField(now, field);
        if (same(from, value)) continue;
        if (keepStops || (keepDates && dateFields.includes(field)) || !same(from, getField(sent, field))) {
          kept.push(label(field));
          continue;
        }
        next = putField(next, field, value);
        filled.push({ field, from, to: value });
      }
      onAnswer(next, filled);
      setMessages([...history, { role: "assistant", content: a.reply, filled, kept, suggestions: a.suggestions,
        rejected: a.rejected.map((r) => `${label(r.field)} (${r.reason})`) }]);
    } catch (e) {
      const detail = e instanceof ApiError ? (e.body as { detail?: unknown })?.detail : null;
      const why = abort.signal.aborted ? null : typeof detail === "string" ? detail : "The assistant didn't answer. The form still works without it.";
      if (e instanceof ApiError && e.status === 429) onLeft(0);
      const typing = !!input.current?.value.trim();
      setMessages(messages);
      if (!typing) setText(content);  // back in the box to edit, unless something else is being typed there
      if (why || typing) setUnsent({ why, message: content });
    } finally { setBusy(false); }
  };

  const undo = (changes: Change[]) => {
    const now = live.current;
    if (now) onUndo(changes.filter((c) => inForm(now, c)).reduce((f, c) => putField(f, c.field, c.from), now));
  };

  const last = messages.at(-1);
  const mood: Mood = busy ? "thinking" : unsent || last?.role !== "assistant" ? "waiting" : last.suggestions?.length ? "asking" : last.filled?.length ? "happy" : "waiting";
  return (
    <aside aria-label="Trip assistant" className={`assistant ${open ? "" : "hidden"} ${closing ? "closing" : ""}`}>
      <div className="assistant-panel">
      <div className="flex items-center justify-between gap-2.5 border-b border-line px-4 py-3.5">
        <Sun size={40} mood={mood} rising />
        <div className="min-w-0 flex-1">
          <h2>Trip assistant</h2>
          <p className="text-sm text-muted">{busy ? "Thinking…" : left === null ? "Sees your form as you edit it" : `${left}% of this month’s AI help left`}</p>
        </div>
        <Button className="!px-3 !py-1.5 text-sm" onClick={close}>Close</Button>
      </div>

      <div ref={scroller} className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto overflow-x-hidden scroll-smooth p-4 motion-reduce:scroll-auto" aria-live="polite">
        {!messages.length && (
          <>
            <h2 className="mt-2">{editing ? "What should change?" : "Where to next?"}</h2>
            <p className="text-muted">Describe the trip and I’ll fill in the form. Nothing is saved until you press Save trip.</p>
            {left !== null && <p className="text-sm text-muted">Your messages and this form are sent to OpenAI. FlightLens’s owner sees how much you use, not what you write.</p>}
            {!editing && EXAMPLES.map((e) => <button key={e.title} type="button" className="starter" onClick={() => fill(e.text)}><span className="block font-medium">{e.title}</span><span className="block text-sm text-muted">{e.text}</span></button>)}
            {offered.map((q) => <button key={q} type="button" className="starter" disabled={out} onClick={() => send(q)}>{q}</button>)}
          </>
        )}
        {messages.map((m, i) => m.role === "user" ? <p key={i} className="said rise">{m.content}</p> : (
          <div key={i} data-last={i === messages.length - 1 || undefined} className="rise min-w-0 space-y-2.5">
            <p className="whitespace-pre-wrap break-words">{m.content}</p>
            {!!m.filled?.length && <ChangeCard changes={m.filled} form={form} onOpen={goTo} onUndo={() => undo(m.filled!)} />}
            {!!m.kept?.length && <p className="text-sm text-muted">Kept your edit: {m.kept.join(", ")}</p>}
            {!!m.rejected?.length && <p className="text-sm font-medium">Couldn’t fill in: {m.rejected.join(", ")}</p>}
          </div>
        ))}
        {!busy && last?.role === "assistant" && (!!last.suggestions?.length || ready) && (
          <div className="rise flex flex-wrap gap-2">
            {last.suggestions?.map((s) => <Pill key={s} on={false} aria-pressed={undefined} disabled={out} onClick={() => send(s)}>{s}</Pill>)}
            {ready && <Pill on={false} aria-pressed={undefined} onClick={() => goTo("save")}>Go to Save trip</Pill>}
          </div>
        )}
        {busy && <Thinking />}
        {out && !busy && !unsent && <p role="status" className="warn rise">You’ve used this month’s AI help. It starts again on the 1st. The form still works without it.</p>}
        {unsent && !busy && (
          <div role="alert" className="warn rise">
            <p className="font-medium">{unsent.why ?? "Stopped."}</p>
            <p className="mt-1 line-clamp-3 break-words text-sm text-muted">Not sent: “{unsent.message}”</p>
            {!out && <button type="button" onClick={() => send(unsent.message)} className="link mt-1.5">{unsent.why ? "Try again" : "Send it again"}</button>}
          </div>
        )}
      </div>

      <form className="border-t border-line px-4 py-3" onSubmit={(e) => { e.preventDefault(); send(); }}>
        {messages.length > 0 && (
          <div className="mb-2 flex gap-1.5 overflow-x-auto p-0.5 [scrollbar-width:none]">
            {offered.map((q) => <Pill key={q} on={false} aria-pressed={undefined} className="shrink-0 !px-2.5 !py-1 text-xs" onClick={() => send(q)} disabled={busy || out}>{q}</Pill>)}
          </div>
        )}
        <textarea ref={input} rows={2} maxLength={4000} aria-label="Message" value={text} className="input block max-h-[40vh] resize-none"
          placeholder={example ? `${example}  [Tab to use]` : "Ask anything, or describe a change"}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(); }
            // Only in an empty box, so Tab still moves on once there is text (Shift+Tab always does).
            if (e.key === "Tab" && !e.shiftKey && example && !text) { e.preventDefault(); fill(example); }
          }} />
        <div className="mt-2 flex items-center justify-between gap-2">
          <span className="text-sm text-muted">Shift+Enter for a new line</span>
          {busy ? <Button key="stop" onClick={() => request.current?.abort()}>Stop</Button>
            : <Button key="send" kind="ink" type="submit" disabled={out || !text.trim()}>Send</Button>}
        </div>
      </form>
      </div>
    </aside>
  );
}

/** What one answer changed. Each row goes to its field; rows undone or edited since are struck through. */
function ChangeCard({ changes, form, onOpen, onUndo }: { changes: Change[]; form: FormState; onOpen: (field: string) => void; onUndo: () => void }) {
  const current = changes.filter((c) => inForm(form, c)).length;
  return (
    <div className="rounded-lg border border-line">
      <div className="flex items-center justify-between gap-2 px-3 py-2 text-sm">
        <span className="font-medium">{plural(changes.length, "field")} updated</span>
        {current > 0
          ? <button type="button" onClick={onUndo} className="link">{changes.length === 1 ? "Undo" : current === changes.length ? "Undo all" : `Undo remaining ${current}`}</button>
          : <span className="text-muted">No longer in the form</span>}
      </div>
      {changes.map((c) => {
        const on = inForm(form, c);
        return (
          <button key={c.field} type="button" onClick={() => onOpen(c.field)} title="Show in the form" className={`block w-full border-t border-line px-3 py-2 hover:bg-panel ${on ? "" : "text-muted line-through"}`}>
            <span className="block text-sm text-muted">{label(c.field)}</span>
            <span className="block break-words">
              <span className="text-muted">{show(c.field, c.from)}</span> <span aria-label="changed to">→</span> <span className="font-medium">{show(c.field, c.to)}</span>
            </span>
          </button>
        );
      })}
    </div>
  );
}

function Thinking() {
  const [slow, setSlow] = useState(false);
  useEffect(() => { const t = setTimeout(() => setSlow(true), 8000); return () => clearTimeout(t); }, []);
  return (
    <div className="rise">
      <p className="mb-2 text-sm text-muted">{slow ? "Still thinking" : "Thinking"}</p>
      <div className="working w-30" />
    </div>
  );
}
