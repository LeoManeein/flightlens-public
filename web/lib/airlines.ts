/** Airlines the form knows by name. Any other airline works by its 2-character code. */
const AIRLINES: Record<string, string> = {
  "5J": "Cebu Pacific", "6E": "IndiGo", "7C": "Jeju Air", A3: "Aegean", AA: "American", AC: "Air Canada", AD: "Azul",
  AE: "Mandarin Airlines", AF: "Air France", AI: "Air India", AK: "AirAsia", AM: "Aeromexico", AR: "Aerolíneas Argentinas",
  AS: "Alaska", AT: "Royal Air Maroc", AV: "Avianca", AY: "Finnair", AZ: "ITA Airways", B6: "JetBlue", BA: "British Airways",
  BC: "Skymark", BR: "EVA Air", BT: "airBaltic", BW: "Caribbean Airlines", BX: "Air Busan", CA: "Air China", CM: "Copa",
  CZ: "China Southern", DD: "Nok Air", DE: "Condor", DL: "Delta", EI: "Aer Lingus", EK: "Emirates", ET: "Ethiopian", EW: "Eurowings",
  EY: "Etihad", F8: "Flair", F9: "Frontier", FD: "Thai AirAsia", FI: "Icelandair", FR: "Ryanair", FZ: "flydubai", G3: "GOL",
  G4: "Allegiant", G9: "Air Arabia", GA: "Garuda Indonesia", GF: "Gulf Air", H2: "Sky Airline", HA: "Hawaiian", HU: "Hainan Airlines",
  IB: "Iberia", IT: "Tigerair Taiwan", JA: "JetSMART", JL: "Japan Airlines", JQ: "Jetstar", JU: "Air Serbia", KE: "Korean Air",
  KL: "KLM", KQ: "Kenya Airways", LA: "LATAM", LH: "Lufthansa", LJ: "Jin Air", LO: "LOT", LX: "Swiss", MH: "Malaysia Airlines",
  MM: "Peach", MS: "EgyptAir", MU: "China Eastern", MX: "Breeze", NH: "ANA", NK: "Spirit", NZ: "Air New Zealand", OS: "Austrian",
  OU: "Croatia Airlines", OZ: "Asiana", PC: "Pegasus", PD: "Porter", PG: "Bangkok Airways", PK: "Pakistan International",
  PR: "Philippine Airlines", QF: "Qantas", QH: "Bamboo Airways", QR: "Qatar Airways", RJ: "Royal Jordanian", RO: "TAROM",
  SA: "South African Airways", SK: "SAS", SL: "Thai Lion Air", SM: "Air Cairo", SN: "Brussels Airlines", SQ: "Singapore Airlines",
  SV: "Saudia", SY: "Sun Country", TG: "Thai Airways", TK: "Turkish Airlines", TP: "TAP Portugal", TR: "Scoot", TS: "Air Transat",
  TW: "T’way Air", U2: "easyJet", UA: "United", UL: "SriLankan", UO: "HK Express", UP: "Bahamasair", UX: "Air Europa",
  VA: "Virgin Australia", VB: "Viva", VN: "Vietnam Airlines", VS: "Virgin Atlantic", VY: "Vueling", VZ: "Thai Vietjet", W6: "Wizz Air",
  WM: "Winair", WN: "Southwest", WS: "WestJet", WY: "Oman Air", XP: "Avelo", XY: "flynas", Y4: "Volaris",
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
