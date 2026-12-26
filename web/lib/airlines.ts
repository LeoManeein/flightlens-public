/** Airlines the form knows by name. Any other airline works by its 2-character code. */
const AIRLINES: Record<string, string> = {
  AA: "American", AC: "Air Canada", AF: "Air France", AM: "Aeromexico", AS: "Alaska", AV: "Avianca", AY: "Finnair", B6: "JetBlue",
  BA: "British Airways", CM: "Copa", DD: "Nok Air", DL: "Delta", EI: "Aer Lingus", EK: "Emirates", F8: "Flair", FD: "Thai AirAsia", F9: "Frontier", FI: "Icelandair",
  G4: "Allegiant", HA: "Hawaiian", IB: "Iberia", JL: "Japan Airlines", KE: "Korean Air", KL: "KLM", LA: "LATAM", LH: "Lufthansa",
  LX: "Swiss", MX: "Breeze", NH: "ANA", NK: "Spirit", PD: "Porter", PG: "Bangkok Airways", QF: "Qantas", QR: "Qatar Airways", SL: "Thai Lion Air", SQ: "Singapore Airlines",
  SY: "Sun Country", TG: "Thai Airways", TK: "Turkish Airlines", TP: "TAP Portugal", TS: "Air Transat", UA: "United", VS: "Virgin Atlantic", VZ: "Thai Vietjet", WN: "Southwest",
  WS: "WestJet", XP: "Avelo", Y4: "Volaris",
};
export const AIRLINE_NAMES = Object.values(AIRLINES).sort();
export const airlineName = (code: string) => AIRLINES[code] ?? code;

/** An operator nobody could match to a code comes as a whole name: "Republic Airways as American Eagle". */
export const isAirlineCode = (code: string) => /^[A-Z0-9]{2}$/.test(code);
/** The airlines to name for a trip. Operators known only by a long name are left out (`operatorsOf` lists them). */
export function sellersOf(codes: string[]): string[] {
  const all = [...new Set(codes)], known = all.filter(isAirlineCode);
  return known.length ? known : all;
}
export const operatorsOf = (codes: string[]) => (codes.some(isAirlineCode) ? [...new Set(codes)].filter((c) => !isAirlineCode(c)) : []);

const plain = (s: string) => s.toLowerCase().replace(/\b(airlines?|airways|air lines)\b/g, "").replace(/[^a-z0-9]/g, "");
/** "Frontier", "frontier airlines" or "F9" → "F9"; null when it isn't recognized. */
export function airlineCode(text: string): string | null {
  const t = text.trim();
  const named = Object.entries(AIRLINES).find(([, name]) => name.toLowerCase() === t.toLowerCase() || (plain(t) && plain(name) === plain(t)));
  return named?.[0] ?? (/^[a-z0-9]{2}$/i.test(t) ? t.toUpperCase() : null);
}
