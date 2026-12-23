import type { Metadata } from "next";
import Link from "next/link";
import { ThemeToggle } from "@/components/theme-toggle";
import "./globals.css";

// Runs before paint so a saved dark theme doesn't flash light.
const THEME_SCRIPT = `try{var m=localStorage.getItem("theme")||"system";if(m==="dark"||(m==="system"&&matchMedia("(prefers-color-scheme: dark)").matches))document.documentElement.classList.add("dark")}catch(e){}`;

export const metadata: Metadata = { title: "FlightLens", description: "Personal cash flight search" };

const nav = [
  { href: "/", label: "Overview" },
  { href: "/edit", label: "New trip" },
  { href: "/monitor", label: "Monitor" },
  { href: "/settings", label: "Settings" },
];

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_SCRIPT }} />
      </head>
      <body className="min-h-screen font-sans antialiased">
        <header className="border-b border-slate-200 bg-white/80 backdrop-blur dark:border-slate-800 dark:bg-slate-900/80">
          <div className="mx-auto flex max-w-6xl items-center gap-6 px-4 py-3">
            <Link href="/" className="text-lg font-semibold tracking-tight">
              Flight<span className="text-sky-600">Lens</span>
            </Link>
            <nav className="flex gap-4 text-sm text-slate-600 dark:text-slate-300">
              {nav.map((n) => (
                <Link key={n.href} href={n.href} className="hover:text-sky-600">{n.label}</Link>
              ))}
            </nav>
            <ThemeToggle />
          </div>
        </header>
        <main className="mx-auto max-w-6xl px-4 py-6">{children}</main>
      </body>
    </html>
  );
}
