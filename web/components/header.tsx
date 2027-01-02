"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useSyncExternalStore } from "react";
import { useMe } from "@/lib/me";
import { chooseTheme, onTheme, savedTheme, Theme, THEMES } from "@/lib/theme";

const TABS: { href: string; label: string; also?: string }[] = [
  { href: "/", label: "Trips", also: "/trip" },
  { href: "/monitor", label: "Activity" },
  { href: "/settings", label: "Settings" },
];

export const useTheme = () => useSyncExternalStore<Theme>(onTheme, savedTheme, () => "system");

export function Header() {
  const path = usePathname();
  const theme = useTheme();
  const me = useMe();
  const tabs = me?.role === "owner" && me.email ?  /* only on the server, where people sign in */ [...TABS, { href: "/admin", label: "Admin" }] : TABS;
  return (
    <header className="topbar">
      <Link href="/" className="logo"><Logo />FlightLens</Link>
      <span className="picker"><select className="select" aria-label="Theme" value={theme} onChange={(e) => chooseTheme(e.target.value as Theme)}>
        {THEMES.map(([value, name]) => <option key={value} value={value}>{name}</option>)}
      </select></span>
      <nav className="contents" aria-label="Main">
        {tabs.map((t) => <Link key={t.href} href={t.href} className="tab" aria-current={path === t.href || path === t.also ? "page" : undefined}>{t.label}</Link>)}
        {/* Cloudflare's own page, on this address: it ends the sign-in. Locally nobody signs in. */}
        {me?.email && <a href="/cdn-cgi/access/logout" className="tab logout">Log out</a>}
        <Link href="/edit" className="btn" aria-current={path === "/edit" ? "page" : undefined}>New trip</Link>
      </nav>
    </header>
  );
}

/** Sunrise: the sun coming up in a plane window. The same drawing as app/icon-light.svg, in the theme's colors. */
function Logo() {
  return (
    <svg width="30" height="30" viewBox="0 0 32 32" fill="currentColor" aria-hidden>
      <path fillRule="evenodd" d="M15 1.2h2A9.8 9.8 0 0 1 26.8 11v10A9.8 9.8 0 0 1 17 30.8h-2A9.8 9.8 0 0 1 5.2 21V11A9.8 9.8 0 0 1 15 1.2zM15 4.2A6.8 6.8 0 0 0 8.2 11v10h15.6V11A6.8 6.8 0 0 0 17 4.2z" />
      <path d="M9.8 19.6a6.2 6.2 0 0 1 12.4 0z" fill="var(--accent)" />
    </svg>
  );
}
