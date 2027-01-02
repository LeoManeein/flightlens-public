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
    flex?: FlexDates | null;  // flexible dates (flexible.py). Left out for exact ones, and for trips saved before there were any
  };
  outbound: LegPrefs;
  return: LegPrefs;
  prefs: {
    max_stops: number; max_duration_hours: number | null; carry_on_required: boolean; exclude_carriers: string[];
    only_carriers?: string[];  // left out when any airline is fine
   
    min_hours_at_destination: number | null; same_home_airport: boolean; other_city_home: boolean; pto_day_cost: number; extra_day_value: number;
  };
  target_price: number | null;
  reference_observations: { price: number; description: string; observed: string | null }[];
  monitor: {
    enabled: boolean; weekday: string | null; times: string[]; verify_top: number; max_calls_per_run: number;
    recheck_after_days: number; recheck_price_move: number; alerts: boolean; alert_min_drop: number;
  };
  watch: Watch[];
  tour?: Tour | null;  // several stops, instead of the dates above
};
/** What someone asked for in flexible dates. `nights` null: weekends, or one way. `estimate`: too many to search in full, so only
 *  the ones chosen are (`dates.pairs`, or `outbound_dates` for one way), and until then none. */
export type FlexDates = { one_way: boolean; nights: [number, number] | null; months: string[]; leave_on: string[]; home_on: string[]; skip_weeks: string[]; around?: string | null; all: boolean; estimate: boolean };
/** One trip. `ret` is null one way. */
export type FlexTrip = { depart: string; ret: string | null };
/** What flexible dates come to (POST /api/trip-dates). `trips` is null when there are too many to search in full. */
export type FlexPlan = {
  problem: string | null; count: number; direct: boolean; cap: number; lengths: number[]; sampled: number[]; chosen: FlexTrip[]; automatic: number;
  trips: (FlexTrip & { long_weekend: string | null })[] | null; weeks: { week: string; first: string; last: string; on: boolean; holiday: string | null }[];
  paid: number; estimate_paid: number; all_paid: number | null;
  leaves_on_holiday: boolean;  // it starts a long weekend, so trips may leave that day in place of flying home on it
  after_work: string | null; holidays: { date: string; name: string }[];  // leaving later than this uses no day off
};
/** Google's price estimates. They have no flights. `price` null: no answer for that trip, which isn't "no flights". */
export type Estimates = { at: string; failed: number; origin: string | null; destination: string | null; prices: (FlexTrip & { price: number | null; days_off: DaysOff })[] };
/** The fewest and most days off a trip takes, before its flights are known. Null one way. */
export type DaysOff = [number, number] | null;
export type TourPlace = { place: string; nights: number; by: "fly" | "own"; overnight: boolean;
  day?: string | null; day_until?: string | null };  // when the flight here leaves: a day, or the first and last of a range. Missing: any day that fits
/** The days the flights from and to home leave, which can move by `flex_days`, or run to the `until` days. Nights are the least wanted. */
export type Tour = { leave: string; back: string; flex_days: number; places: TourPlace[]; any_order: boolean; home_by: "fly" | "own"; leave_until?: string | null; back_until?: string | null;
  there?: LegPrefs; between?: LegPrefs; home?: LegPrefs };  // when flights from home, between stops and home may leave and land. Missing: any time

export type Watch = { label: string; out_date: string; out_flights: string[]; ret_date: string | null; ret_flights: string[] };
export type Beat = {
  price: number; seller: string; source: "user_reported" | "airline_direct"; at: string; depart: string; ret: string;
  flights: string | null; note: string | null;
};
export type WatchStatus = Watch & {
  flights: string; key: string | null; in_latest_search: boolean; search_price: number | null;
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
  none_listed: boolean;  // every search worked and listed no flights, which isn't the same as none that fit
  tour?: boolean; cities?: string[] | null; over_limit?: number;  // several stops: each flight and day is one search
  edited?: boolean; tickets_confirmed?: number;  // `edited`: the trip has changed since, so what this run found can't be worked out
};

/** `needs_key`: a friend who hasn't saved a working SerpApi key, so can't add trips or search. `email_alerts`: whether they
 *  turned theirs on. Null: not set up on the server. Until the owner's are on, their flight alerts go to Discord. `offer_email`: a
 *  friend who hasn't said yes or no to them yet. */
export type Me = { email_alerts: boolean | null; offer_email: boolean; email: string | null; role: "owner" | "friend"; needs_key: boolean; has_trips: boolean };
/** An invited friend, with how their searches are doing (never what they search for). `status` is the worst of their trips' latest runs. */
export type Person = {
  id: string; email: string; invited_at: string; signed_in_at: string | null; last_run: string | null; status: "ok" | "partial" | "failed" | null; errors: string[];
  paid_used: number | null; paid_cap: number | null; has_key: boolean;
  assistant_used: number; assistant_limit: number;  // dollars this month
};

/** Whether the trip assistant can be used, and how much of a friend's month is left. The owner has no limit: null. */
export type AssistantStatus = { available: boolean; left_percent: number | null };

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
type FriendCost = { search: RunCost; track: RunCost; scheduled: RunCost; owner?: undefined };
/** The paid parts of the owner's search: price estimates to choose dates by, and round trips over 31 nights. */
type OwnerCost = { owner: { estimates: number; long: number } };
export type SearchCost = FriendCost | OwnerCost;

export type TripSummary = {
  tour?: string[];  // the cities of a trip with several stops
  path?: (Place & { own: boolean })[];  // and every place from home and back, in the cheapest order. `own`: reached without a flight
  from: Place; to: Place; best: (Pick & { depart: string; ret: string }) | null; dates: { total: number; failed: number }; dates_left: boolean; none_listed: boolean;
  one_way: { total: number; failed: number; price: number | null };
  recent: { at: string; price: number | null; confirmed: number | null }[];
  trip: Trip; last_search: string | null; best_price: number | null; best_verified_price: number | null; last_job: Job | null;
  price_to_beat: Beat | null;
  search_cost: SearchCost | null;  // null: free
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
export type OfferCheck = { status: string; price: number | null; fares: string | null; checked_at: string; outdated: boolean; carry_on?: string; book?: { seller: string; token: string; ticket: number }[] };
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
  /** Set when nothing fits: how many options each rule hides, and the one change that lets in the most (ruled_out.py).
   *  No `rules`: in every saved option the flight home leaves before the flight there lands. */
  ruled_out: { total: number; rules: { field: string; n: number }[]; fix: { field: string; value: unknown; fits: number; offer: Offer; needs_fare: boolean; stay_hours: number } | null } | null;
};
/** One departing or return flight. `price` is for the round trip, in the latest search. `was`: an earlier search's price, when the latest has none. */
export type FlightRow = {
  key: string; flight: Itinerary; price: number | null; group: "fits" | "fare" | "breaks"; reasons: string[]; was: { at: string; price: number } | null;
  needs_fare: boolean;  // this flight's own lowest fare has no carry-on. `group` is about the round trip
};
/** What two flights cost in one search. `out` and `back`: each as its own ticket. `unknown`: that search failed. */
export type PairPrice = { id: number; started_at: string; price: number | null; airline: number | null; unknown: boolean; out: number | null; back: number | null };
/** The flights to pick from on one choice of dates (flights.py). */
export type Flights = {
  run: number | null; out: FlightRow[]; back: FlightRow[]; all_priced: boolean;
  picked: { out: string; back: string; flights: Itinerary[]; stay_hours: number; offers: Offer[]; history: PairPrice[] } | null;
  earlier: { at: string; price: number | null; out: string; back: string; depart: string; ret: string }[];  // `depart` and `ret` are local flight times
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
/** What the form's stops would search (POST /api/tour-plan). `problem`: why they can't be. */
export type TourPlan = { searches: number | null; paid: number | null; plans: number | null; nights: number; spare: number; problem: string | null;
  stays: [number, number][] | null; left_out: string[] };  // the fewest and most nights at each stop, and the days chosen that don't fit
/** `through`: only on the way home, to use a round trip from the first city. */
export type TourStay = { place: Place; nights: number; asked: number; through: boolean };
export type TourOption = Offer & { search_price: number; fits: boolean };
export type TourFlight = {
  day: string; lands: string; from: Place; to: Place; picked: string | null; price: number | null;
  history: Omit<PairPrice, "out" | "back">[];  // what the picked flight, or its round trip, cost in each search of that day
  options: TourOption[]; side: 0 | 1;  // a round trip among them is one ticket for the first and last flight: `side` is which of its two this is
  state: "ok" | "none" | "empty" | "failed" | "limited" | "new" | "own";  // own: the traveler gets there without a searched flight
};
/** The plan someone watches. `first`: the first total the airlines confirmed since. `plan` and `picks` (a flight for each leg) show it. */
export type TourWatch = {
  since: string; price: number | null; confirmed: boolean; first: number | null; left: boolean; conflict: boolean; checks: number;
  plan: string | null; picks: (string | null)[]; stops: TourStay[]; leave: string; back: string;
  tickets: { from: string; to: string; day: string; state: TourFlight["state"] | "left_out" }[];  // left_out: the trip no longer searches it
};
/** A plan as it is on the page, to confirm or watch it. */
export type PickedPlan = { plan: string; tickets: string[] };
/** The flights on the page of any other trip, and how to buy them, to confirm. */
export type PickedFlights = { flights: string; ticketing: Offer["ticketing"] };
/** A trip with several stops: its cheapest plans, and the flights of one of them. A price is null when any flight in it is unknown. */
export type TourView = {
  watch: TourWatch | null; run_checks: number | null;  // paid checks to confirm the cheapest plan and the watched one
  run: { id: number; started_at: string } | null; confirmable: boolean; n_plans: number; n_priced: number; n_short: number; highest: number | null;
  searches: { total: number; failed: number; limited: number; missing: number };
  plans: { id: string; price: number; leave: string; back: string; stops: TourStay[] }[];
  chosen: { id: string; watched: boolean; price: number | null; leave: string; back: string; conflict: boolean; saves_through: number | null; stays: TourStay[]; flights: TourFlight[] };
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
  partly_priced?: number;  // round trips over 31 nights that only the free search looked at, which lists few of them
  estimates?: { at: string; origin: string | null; destination: string | null; prices: { depart: string; ret: string | null; days_off: DaysOff; price: number }[] } | null;  // the cheapest dates that aren't searched
  needs_search?: boolean;  // the rules are looser than in the last search, which left out flights that may fit now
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

export const startJob = (trip: string, kind: "search" | "verify" | "track", extra: { verify_top?: number; max_calls?: number; selection?: PickedPlan | PickedFlights } = {}) =>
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

/** Alert emails (services.email_alerts_status). A friend's only go to the address they were invited with; the owner says where. */
export type EmailAlerts = { available: boolean; on: boolean; to: string | null };
export type SentAlert = { key: string; kind: string; trip: string | null; price: number | null; title: string; sent_at: string };
