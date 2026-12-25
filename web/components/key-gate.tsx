"use client";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect } from "react";
import { useMe } from "@/lib/me";

/** Sends a friend without a SerpApi key to the setup page when there is nothing else to do. With saved trips they can still
 *  look around, under a reminder. The server refuses new trips and searches either way. */
export function KeyGate() {
  const me = useMe(), path = usePathname(), router = useRouter();
  const needed = !!me?.needs_key && path !== "/setup";
  useEffect(() => {
    const newTrip = path === "/edit" && !new URLSearchParams(window.location.search).has("name");
    if (needed && (newTrip || (path === "/" && !me?.has_trips))) router.replace("/setup");
  }, [needed, path, me, router]);
  if (!needed) return null;
  return <div className="page !pb-0"><p className="warn font-medium">Add your SerpApi key to search flights. <Link href="/setup" className="underline">Set it up</Link></p></div>;
}
