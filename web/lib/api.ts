// Typed client for the FlightLens FastAPI backend.
// In dev (`npm run dev`), set NEXT_PUBLIC_API=http://127.0.0.1:8000 and run `flightlens serve --dev`.
export const API = process.env.NEXT_PUBLIC_API ?? "";

export type Window = { start: string | null; end: string | null } | null;
export type LegPrefs = { depart_between: Window; arrive_between: Window; arrive_same_day: boolean };
export type Trip = {
  name: string;
  origin: string;
  destination: string;
  outbound_dates: string[];
  inbound_dates: string[];
  dates: {
    start: string | null;
    end: string | null;
    patterns: { depart: string; return: string }[];
    pairs: [string, string][];
    exclude_dates: string[];
    extend_through_holidays: boolean;
  };
  outbound: LegPrefs;
  return: LegPrefs;
  prefs: {
    max_stops: number; max_duration_hours: number | null; carry_on_required: boolean; exclude_carriers: string[];
    min_hours_at_destination: number | null; same_home_airport: boolean; other_city_home: boolean; pto_day_cost: number; extra_day_value: number;
  };
  target_price: number | null;
  reference_observations: { price: number; description: string; observed: string | null }[];
  monitor: {
    enabled: boolean; times: string[]; verify_top: number; max_calls_per_run: number;
    recheck_after_days: number; recheck_price_move: number; alerts: boolean; alert_min_drop: number;
  };
  watch: Watch[];
};

export type Watch = { label: string; out_date: string; out_flights: string[]; ret_date: string | null; ret_flights: string[] };
export type Beat = {
  price: number; seller: string; source: "user_reported" | "airline_direct"; at: string; depart: string; ret: string;
  flights: string | null; note: string | null;
};
export type WatchStatus = Watch & {
  flights: string; in_latest_search: boolean; search_price: number | null;
  latest_check: { verified_price: number | null; sellers: string | null; fares: string | null; checked_at: string; status: string } | null;
  history: { at: string; price: number }[];
};

export type Job = {
  id: number; job: string; trip: string | null; trigger: string; started_at: string; finished_at: string | null;
  status: "running" | "ok" | "partial" | "failed" | "skipped"; detail: string | null; serp_calls: number; run_id: number | null;
};

/** What one run found (summary.py). Prices are what it found then, not today's. */
export type RunSummary = Job & {
  city: string | null; dates_total: number; dates_failed: number; one_way_total: number; one_way_failed: number; backup_searches: number;
  price: number | null; previous_price: number | null; checked: number; reused: number; checks_failed: number; confirmed_price: number | null; one_way_confirmed: number | null; previous_confirmed: number | null;
  alerts: string[];
};

/** `needs_key`: a friend who hasn't saved a working SerpApi key, so can't add trips or search. */
export type Me = { email: string | null; role: "owner" | "friend"; needs_key: boolean; has_trips: boolean };
/** An invited friend, with how their searches are doing (never what they search for). `status` is the worst of their trips' latest runs. */
export type Person = {
  id: string; email: string; invited_at: string; signed_in_at: string | null; last_run: string | null; status: "ok" | "partial" | "failed" | null; errors: string[];
  paid_used: number | null; paid_cap: number | null; has_key: boolean;
};

/** The nightly encrypted backup. `last_ok`: the last one that included everything. `overdue`: that was more than a night ago. */
export type Backup = { on: boolean; last_ok: string | null; overdue: boolean; problem: string | null; stored_bytes: number | null };

export type Place = { code: string; label?: string; city: string | null; lat: number | null; lon: number | null };
/** The price shown for one choice of dates. `confirmed`: a current check found the airline itself selling at this price.
 *  `rank_price` and `rank_cost` decided its place in the list; they and the other `rank_` numbers come from the search price when that one
 *  ranks better. Everything else is about the flights whose price is shown. */
export type Pick = {
  price: number; confirmed: boolean; at: string; provider: string; carry_on: string; ticketing: Offer["ticketing"]; carriers: string[];
  legs: [string, string][];  // the airports of each flight shown
  cheaper: { price: number; carriers: string[]; legs: [string, string][] } | null;  // beside a confirmed price: flights that rank better for less, not confirmed
  rank_price: number; rank_cost: number; rank_pto_days: number; rank_stay_hours: number | null; pto_days: number; stay_hours: number | null; days_there: number | null;
};

/** What a friend's search would use of their paid searches (services.search_cost). `uses` if each is answered the first time. */
export type RunCost = { limit: number; uses: number; needs: number; dates: number; covered: number; round_trips: boolean };
export type SearchCost = { search: RunCost; track: RunCost; scheduled: RunCost };

export type TripSummary = {
  from: Place; to: Place; best: (Pick & { depart: string; ret: string }) | null; dates: { total: number; failed: number }; dates_left: boolean;
  one_way: { total: number; failed: number; price: number | null };
  recent: { at: string; price: number | null; confirmed: number | null }[];
  trip: Trip; last_search: string | null; best_price: number | null; best_verified_price: number | null; last_job: Job | null;
  price_to_beat: Beat | null;
  search_cost: SearchCost | null;  // null: the owner, whose searches are free
};

export type Itinerary = {
  origin: string; destination: string; depart: string; arrive: string; stops: number; duration_min: number;
  flights: string[]; via: string[]; carriers: string[]; summary: string;
};
export type Offer = {
  price: number; currency: string; ticketing: "single_ticket" | "separate_tickets"; provider: string; observed_at: string;
  seller: string; seller_name: string | null; carriers: string[]; key: string; itineraries: Itinerary[];
  carry_on?: string; reasons?: string[]; links: { label: string; url: string }[];
  pto_days?: number | null; stay_hours?: number | null; days_there?: number | null; effective_cost?: number | null;
  check?: OfferCheck | null; fit_price?: number | null;
};
export type OfferCheck = { status: string; price: number | null; fares: string | null; checked_at: string; outdated: boolean; carry_on?: string };
export type Pair = {
  depart: string; ret: string; status: string; errors: string[]; options: Offer[]; needs_fare: Offer[]; rejected: Offer[];
  depart_holiday: string | null; ret_holiday: string | null; pick: Pick | null;
  verified: {
    price: number; fares: string | null; checked_at: string; search_price: number; search_carry_on: string; carry_on: string; offer: Offer;
    links: { label: string; url: string }[]; effective_cost: number | null;
  } | null;
  older_check: { price: number; fares: string | null; checked_at: string; why: string; flights: string; in_search: boolean; carry_on: string; offer: Offer; links: { label: string; url: string }[] } | null;
  same_home_price: number | null;
  n_passing: number; n_needs_fare: number; n_rejected: number;
};
export type FareQuote = {
  seller: string; airline_direct: boolean; price: number; fare_name: string | null; carry_on: string;
  baggage: string[]; conditions: string[];
};
export type Verification = {
  id: number; checked_at: string; status: string; search_price: number; verified_price: number | null;
  now_search_price: number | null; outdated: boolean;
  sellers: string | null; fares: string | null; carry_on: string; error: string | null; offer: Offer;
  pto_days: number; stay_hours: number | null; days_there: number | null; effective_cost: number | null; rule_reasons: string[]; watched: boolean;
  tickets: { flights: string[]; found: boolean; chosen: FareQuote | null; quotes: FareQuote[] }[];
};
export type Results = {
  run: { id: number; started_at: string; finished_at: string } | null;
  pairs: Pair[]; outbound_only: { depart: string; status: string; error: string | null; options: Offer[] }[];
  inbound_only: { depart: string; status: string; error: string | null; options: Offer[] }[];
  verifications: Verification[]; searches?: { kind: string; status: string; error: string | null }[];
  reference: { price: number; description: string; observed: string | null }[]; target_price?: number | null;
  price_to_beat: Beat | null; watched: WatchStatus[]; from: Place; to: Place;
  leave_from: { code: string; price: number | null; confirmed: boolean }[];  // for a trip with several departure airports
  airport_names: Record<string, string>;
};
export type History = {
  runs: { id: number; started_at: string; best_price: number | null; best_verified: number | null; failed: boolean; dates_failed: number }[];
  quotes: { id: number; depart: string; ret: string; price: number; seller: string; note: string | null; created_at: string; flights: string | null }[];
};
export type Budget = {
  month: string; cap: number; plan_limit: number | null; checked_at: string | null; reserve: number; used: number; ledger_used: number; provider_used: number | null;
  remaining: number; runs_left: number; per_run_allowance: number; manual_available: number;
  settings: { own_limit: number | null; reserve: number }; daily: { day: string; calls: number }[]; key_configured: boolean;
};

export class ApiError extends Error {
  constructor(public status: number, public body: unknown) {
    super(typeof body === "object" && body && "detail" in body ? JSON.stringify((body as { detail: unknown }).detail) : `HTTP ${status}`);
  }
}

/** What went wrong, one line per problem. The API names the field when a value isn't allowed. */
export function problems(e: unknown): string[] {
  const detail = e instanceof ApiError ? (e.body as { detail?: unknown })?.detail : null;
  if (Array.isArray(detail)) return detail.map((d: { loc: (string | number)[]; msg: string }) => `${d.loc.filter((l) => l !== "body").join(" ").replace(/_/g, " ")}: ${d.msg}`);
  if (typeof detail === "string") return [detail];
  return [e instanceof ApiError ? `FlightLens answered with an error (${e.status}).` : "FlightLens didn’t answer. Check that it’s running, then try again."];
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API}${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
    cache: "no-store",
  });
  const body = res.headers.get("content-type")?.includes("json") ? await res.json() : await res.text();
  if (!res.ok) throw new ApiError(res.status, body);
  return body as T;
}

export const startJob = (trip: string, kind: "search" | "verify" | "track", extra: { verify_top?: number; max_calls?: number } = {}) =>
  api<Job>(`/api/trips/${encodeURIComponent(trip)}/jobs`, { method: "POST", body: JSON.stringify({ kind, ...extra }) });

export async function waitForJob(id: number, onUpdate?: (j: Job) => void): Promise<Job> {
  for (;;) {
    const j = await api<Job>(`/api/jobs/${id}`);
    onUpdate?.(j);
    if (j.status !== "running") return j;
    await new Promise((r) => setTimeout(r, 1500));
  }
}

export type WorkCalendar = { country: string; subdiv: string | null; extra_days_off: string[]; worked_holidays: string[];
  free_from: string | null; back_by: string | null };

export type SentAlert = { key: string; kind: string; trip: string | null; price: number | null; title: string; sent_at: string };
