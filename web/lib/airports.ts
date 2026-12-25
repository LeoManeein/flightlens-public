// Cities and their airports (airports.py). A trip keeps one side as codes: "JFK,LGA,EWR".
export type City = { name: string; also?: string; airports: { code: string; name: string }[] };
/** `exact`: the typed text is a code, or a city's full name that can't mean another, so it can be kept without choosing from the list. */
export type Match = { name: string; codes: string[]; exact?: boolean };

export const codesOf = (value: string) => [...new Set(value.toUpperCase().split(/[\s,]+/).filter(Boolean))];
/** "JFK, LGA or EWR" */
export const either = (value: string) => { const c = codesOf(value); return c.length < 2 ? c.join("") : `${c.slice(0, -1).join(", ")} or ${c[c.length - 1]}`; };

export const cityOf = (cities: City[], code: string) => cities.find((c) => c.airports.some((a) => a.code === code));

/** What the form shows in large type: the code of a single airport, else the city, and how many more there are. */
export function titleOf(cities: City[], codes: string[]): string {
  if (codes.length < 2) return codes.join("");
  const names = [...new Set(codes.map((c) => cityOf(cities, c)?.name ?? c))];
  return names[0] + (names.length > 1 ? ` +${names.length - 1}` : "");
}

const plain = (s: string) => s.normalize("NFD").replace(/\p{M}/gu, "").replace(/’/g, "'").toLowerCase();

/** Best matches first: the exact code, then cities that start with the text, then airports and cities that contain it. */
export function findAirports(cities: City[], typed: string): Match[] {
  const t = plain(typed.trim());
  if (!t) return [];
  const ranked: [number, Match, City][] = [];
  for (const c of cities) {
    const name = plain(c.name), city = { name: c.name, codes: c.airports.map((a) => a.code) };
    if (c.also?.toLowerCase() === t) ranked.push([0.5, { ...city, exact: true }, c]);  // after an airport with the same code: LAX, HOU
    else if (name.startsWith(t)) ranked.push([name === t ? 1 : 2, city, c]);
    else if (t.length > 2 && name.includes(t)) ranked.push([5, city, c]);
    for (const a of c.airports) {
      const one = { name: a.name && plain(a.name) !== name ? `${a.name}, ${c.name}` : c.name, codes: [a.code] };
      if (a.code.toLowerCase() === t) ranked.push([0, { ...one, exact: true }, c]);
      else if (c.airports.length > 1 || plain(a.name) !== name) {
        if (plain(a.name).startsWith(t)) ranked.push([plain(a.name) === t ? 1 : 3, one, c]);  // San Jose is in the San Francisco group
        else if (t.length > 2 && plain(a.name).includes(t)) ranked.push([4, one, c]);
      }
    }
  }
  // A city with several airports is meant before a small one of the same name: Miami, London. Portland could be either.
  const named = ranked.filter(([rank]) => rank === 1);
  if (named.length && (named[0][1].codes.length > 1 || named.every(([, , c]) => c === named[0][2]))) named[0][1].exact = true;
  const seen = new Set<string>();
  const best = ranked.sort((a, b) => a[0] - b[0]).map(([, m]) => m).filter((m) => !seen.has(m.codes.join()) && seen.add(m.codes.join())).slice(0, 7);
  // The list can be missing an airport, or not have loaded. Codes still work.
  const codes = codesOf(typed);
  return best.length || !codes.length || !codes.every((c) => /^[A-Z]{3}$/.test(c)) ? best : [{ name: `Use ${codes.join(", ")}`, codes, exact: true }];
}
