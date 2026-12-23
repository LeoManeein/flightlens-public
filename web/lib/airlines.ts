/** Airlines the form knows by name. Any other airline works by its 2-character code. */
const AIRLINES: Record<string, string> = {
  AA: "American", AC: "Air Canada", AF: "Air France", AM: "Aeromexico", AS: "Alaska", AV: "Avianca", AY: "Finnair", B6: "JetBlue",
  BA: "British Airways", CM: "Copa", DL: "Delta", EI: "Aer Lingus", EK: "Emirates", F8: "Flair", F9: "Frontier", FI: "Icelandair",
  G4: "Allegiant", HA: "Hawaiian", IB: "Iberia", JL: "Japan Airlines", KE: "Korean Air", KL: "KLM", LA: "LATAM", LH: "Lufthansa",
  LX: "Swiss", MX: "Breeze", NH: "ANA", NK: "Spirit", PD: "Porter", QF: "Qantas", QR: "Qatar Airways", SQ: "Singapore Airlines",
  SY: "Sun Country", TK: "Turkish Airlines", TP: "TAP Portugal", TS: "Air Transat", UA: "United", VS: "Virgin Atlantic", WN: "Southwest",
  WS: "WestJet", XP: "Avelo", Y4: "Volaris",
};
export const AIRLINE_NAMES = Object.values(AIRLINES).sort();
export const airlineName = (code: string) => AIRLINES[code] ?? code;

const plain = (s: string) => s.toLowerCase().replace(/\b(airlines?|airways|air lines)\b/g, "").replace(/[^a-z0-9]/g, "");
/** "Spirit", "spirit airlines" or "NK" → "NK"; null when it isn't recognized. */
export function airlineCode(text: string): string | null {
  const t = text.trim();
  const named = Object.entries(AIRLINES).find(([, name]) => name.toLowerCase() === t.toLowerCase() || (plain(t) && plain(name) === plain(t)));
  return named?.[0] ?? (/^[a-z0-9]{2}$/i.test(t) ? t.toUpperCase() : null);
}
