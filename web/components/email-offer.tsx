"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState } from "react";
import { Button } from "@/components/kit";
import { api, problems } from "@/lib/api";
import { forgetMe, useMe } from "@/lib/me";

/** Asks a friend with trips, once, whether they want price drops by email. Either answer is saved to their account, so it never
 *  comes back; Settings has the switch. */
export function EmailOffer() {
  const me = useMe(), path = usePathname();
  const [answer, setAnswer] = useState<"yes" | "no" | null>(null), [busy, setBusy] = useState(false), [error, setError] = useState<string | null>(null);
  if (!me?.offer_email || !me.has_trips || me.needs_key || answer === "no" || (path !== "/" && path !== "/trip")) return null;
  const reply = (on: boolean) => {
    setBusy(true); setError(null);
    api("/api/alerts/email", { method: "PUT", body: JSON.stringify({ on }) }).then(() => { forgetMe(); setAnswer(on ? "yes" : "no"); })
      .catch((e) => setError(problems(e)[0])).finally(() => setBusy(false));
  };
  return (
    <div className="page !pb-0">
      <section aria-label="Email alerts" className="box mb-4 flex flex-wrap items-center justify-between gap-x-6 gap-y-3">
        {answer === "yes" ? <p role="status">Email alerts are on. You can change this in <Link href="/settings" className="link">Settings</Link>.</p> : <>
          <div className="min-w-0 flex-1 basis-72">
            <p className="font-medium">Want an email when a price drops?</p>
            <p className="text-sm text-muted">Sent to {me.email}, and at most once a day if a trip’s search fails. FlightLens’s owner runs the email service, so they could see these emails, including your trips.</p>
            {error && <p role="alert" className="mt-1.5 text-sm">{error}</p>}
          </div>
          <div className="flex gap-2"><Button disabled={busy} onClick={() => reply(false)}>Not now</Button><Button kind="go" disabled={busy} onClick={() => reply(true)}>Email me</Button></div>
        </>}
      </section>
    </div>
  );
}
