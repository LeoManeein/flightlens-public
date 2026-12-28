# Data source notes

From live testing in December 2026. The fixtures in `tests/fixtures/` follow the same response shapes with invented data.

## Cash

| Provider | Status | Findings |
|---|---|---|
| **Fli** (`flights` 0.11.1, unofficial Google Flights) | ✅ **Primary discovery** | Works with no key, about 1 s per search (FlightLens spaces searches 2–4 s apart; see below). Returns flight numbers, operating carrier, local times, duration, stops, aircraft and the total price. Round trips return (outbound, return) pairs; the return row carries the round-trip total. Server-side **time windows work** (whole hours). |
| Fli: `bags` / `exclude_basic_economy` filters | ❌ Ignored | Google's search transport drops them with a warning. Carry-on comes from `config/carry_on.yaml`. |
| Fli: `get_booking_options` (seller / OTA vs airline) | ❌ Blocked | Google now requires a browser-signed header (fli#223). Fli prices therefore have seller = UNKNOWN. |
| **SerpApi** Google Flights + Booking Options | ✅ **Seller check** (2026-12-05) | Booking options list every seller with `airline: true` for airline-direct, the fare name (Saver/Main/Econo…) and **that fare's baggage** ("1 free carry-on"). This settles seller *and* carry-on for each fare. Cost: 2 searches per one-way ticket, 3 per round trip, on a free plan of 250/month. |
| Fast Flights 3.1.0 | ⏸ Skipped | Reads the same Google Flights data as Fli. It's a fallback only if Fli breaks. |
| Prices you saw yourself | Manual | `flightlens quote … --seller "<name>"` |

### Observations from the first real run

- Two one-ways came in about 11% cheaper than the best round trip, so searching both was worth it.
- The cheapest raw fares were basic fares without a carry-on, so they're rejected when `carry_on_required: true`.
- A round-trip search only expands the `--expand` cheapest outbounds (default 5) into returns. Discovery
  breadth comes from the one-way searches.

### Google throttles bursts (seen live 2026-12-06)

- A scheduled run fired 33 searches about 0.3 s apart. After roughly 17, Google started answering with
  an `ErrorResponse` page, and 7 searches failed with `SearchParseError: … no ds:1 payload`. Fli's own retry
  (3 tries, about 2 s in total) is too short to get past it. The same search worked again minutes later.
- From a home IP, Google sometimes serves a "Verifying…" page first. Fli resets cookies, and the search passes
  on a later try.
- Fix: `FliProvider` keeps a random 2–4 s gap between requests (one pacer per process, shared by concurrent
  jobs). `run_trip_search` re-runs failed searches once after 60 s (`RETRY_AFTER_S`). A full trip now takes
  about 1.5–2.5 minutes instead of 40 s. A search that fails twice stays a `SOURCE_ERROR`.

### Hosted servers can get blank answers (since 2026-12-16)

- From a hosted server, almost every search began failing in mid-December 2026, while the same version worked from a home
  connection. Google probably treats data-center addresses differently; not confirmed.
- The blank answer arrives where results go, so Fli took it for results and skipped its retry. `fli_provider.py` treats
  flight lists it can't read as no answer, so Fli retries. If that fails it stays a `SOURCE_ERROR`.
- Fix: searches run on a home computer when one is connected (`home.py`). A hosted server never contacts Google itself: without the
  home computer, scheduled searches wait for it for almost 6 hours, then use the SerpApi backup, within its limit.

### Several airports in one search

- Google Flights takes several airports on each side of one search, and so does Fli. SerpApi documents the same
  (`departure_id=JFK,LGA,EWR`) and bills per search; that part hasn't been tried with a paid call yet.
- One combined answer is shorter than separate ones. In one test the lowest price was the same, but some pricier flights were left out.
- Fli's round trips came back to the airport they left from (11 of 11). Mixed airports come from combining one-ways.

### SerpApi backup for failed searches

- A `track` run sends the searches that still fail to SerpApi: at most 10 paid calls, inside the trip's per-run limit and
  the monthly budget. "Search only" never spends.
- A one-way costs 1 call. A round trip costs 2, and only for the cheapest outbound that fits the rules.
- An empty answer is asked again once (a second call), then stays a `SOURCE_ERROR`.

## SerpApi quirks (seen live 2026-12-05)

- Adding `stops` + `show_hidden` made some queries return **no results** for flights that
  exist. FlightLens never sends `stops` and matches flights itself.
- Google sometimes returns an empty result, and SerpApi **caches it for about 1 hour**. A retry
  with `no_cache=true` usually succeeds, so FlightLens retries once. An empty result after the
  retry is a SOURCE_ERROR, never "no flights".
- Repeating a cached query is free, but `no_cache` retries cost a search.

## Google's first page is not the whole list (2026-12-26)

- The search page lists about 9 flights until "View more flights" is pressed, and Fli reads the page as first shown: 9 of 126
  flights in one test. All nonstops were there; most flights with a stop weren't.
- Pressing the button adds `tfu=EgYIABABGAA` to the address. `fli_provider.py` adds it to every page: still one request per page, and
  the same prices.
- The whole list stops at the 300 cheapest flights, which can leave out dear nonstops on busy routes. A full list is followed by one for
  fewer stops. Some dear flights with a stop can still be missing.
- SerpApi's `show_hidden` is the same button. On one route it gave exactly the same flights and prices as the free search. Paid
  searches use it when stops are allowed. They also end at 300, and FlightLens doesn't pay for a second list.
- A round trip asks for returns for only the 5 cheapest departures that fit the trip's rules.

## What the first seller check showed

- The fare shown in Google's search row didn't match either of the airline's own fares. The airline sold a cheaper one directly.
- Two airlines had been rejected by the carry-on rules table, but the check found fares on both that included a bag and
  together beat the best option from search alone. This is why options rejected *only* for carry-on are still checked.

## Google's price calendar, and long round trips

- SerpApi's `google_flights_calendar` gives the lowest price for each leaving day: one paid search covers up to 200 days at one length of stay, or one way. It has prices only, no flights, and takes stops, airlines and hours but not a carry-on. So it only helps to choose dates ([`flexible.py`](../src/flightlens/flexible.py)).
- A list of airports gets no prices, so the calendar is asked for the main airport of a trip that has several. New York is the exception: its city code covers all three.
- The free round-trip search lists few departures once the stay is over 31 nights. The full search through SerpApi takes 2 paid searches, so longer trips use that and say so.
- Return fares are looked up for only the five cheapest departures. Leaving after work saves a day off but is rarely among them, so one of the five is always an evening departure, if there is one.
