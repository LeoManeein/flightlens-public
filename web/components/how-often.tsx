"use client";
import { useContext, useState } from "react";
import { Changed, ChangesContext } from "@/components/changed";
import { Pill } from "@/components/kit";
import type { Trip } from "@/lib/api";
import { WEEKDAYS } from "@/lib/search-times";

/** Off, every day, or every week on one day. */
export function HowOften({ label, monitor: m, onChange }: { label: string; monitor: Trip["monitor"]; onChange: (patch: Partial<Trip["monitor"]>) => void }) {
  const [last, setLast] = useState("tue");  // the day to come back to after a look at "Every day"
  const proposed = useContext(ChangesContext).some((c) => c.field === "monitor.weekday");
  const daily = () => { if (m.weekday) setLast(m.weekday); onChange({ enabled: true, weekday: null }); };
  return (
    <>
      <Changed field="monitor.enabled">
        <div role="group" aria-label={label} className="flex flex-wrap gap-2">
          <Pill on={!m.enabled} onClick={() => onChange({ enabled: false })}>Off</Pill>
          <Pill on={m.enabled && !m.weekday} onClick={daily}>Every day</Pill>
          <Pill on={m.enabled && !!m.weekday} onClick={() => onChange({ enabled: true, weekday: m.weekday ?? last })}>Every week</Pill>
        </div>
      </Changed>
      {((m.enabled && m.weekday) || proposed) && (
        <Changed field="monitor.weekday" className="mt-3.5">
          <span className="label">Day of the week</span>
          <div role="group" aria-label="Day of the week" className="even max-w-[420px]">
            {WEEKDAYS.map(({ id, name }) => <Pill key={id} aria-label={name} on={m.weekday === id} onClick={() => onChange({ weekday: id })}>{name.slice(0, 3)}</Pill>)}
          </div>
        </Changed>
      )}
    </>
  );
}
