import type { Metadata } from "next";
import localFont from "next/font/local";
import { EmailOffer } from "@/components/email-offer";
import { Header } from "@/components/header";
import { KeyGate } from "@/components/key-gate";
import { ICON_SCRIPT, THEME_SCRIPT } from "@/lib/theme";
import "./globals.css";

const geist = localFont({ src: "./fonts/geist-latin.woff2", weight: "100 900", variable: "--font-geist", display: "swap" });

export const metadata: Metadata = { title: "FlightLens", description: "Personal cash flight search" };

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={geist.variable} suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: `${THEME_SCRIPT};${ICON_SCRIPT}` }} />
      </head>
      <body className="antialiased">
        <div className="shell">
          <Header />
          <KeyGate />
          <EmailOffer />
          <main>{children}</main>
        </div>
      </body>
    </html>
  );
}
