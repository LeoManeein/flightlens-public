# FlightLens

Flight search that ranks trips by what they really cost: the fare, the vacation days they use, and how long you get to stay.

**[Try the demo](https://leomaneein.com/demos/flightlens/)** (the real interface on invented flights and prices) · [Case study](https://leomaneein.com/work/flightlens/)

![Trip results ranked by value, with prices confirmed at the airline shown apart from search prices](docs/screenshot.png)

## What it does

- **Searches every date pair** of a flexible trip, as round trips and as two separate one-ways.
- **Applies your rules:** departure and arrival windows, stops, duration, carry-on, and minimum time at the destination. Rejected options stay visible with the reason.
- **Ranks by value**, not only price:

  ```
  effective cost = fare + (PTO days × your cost per day) − (days there × your value per day)
  ```

  Weekends, public holidays and your own days off don't use PTO.
- **Confirms the seller.** A search price may come from an agency or leave out a bag, so shortlisted options are checked for the airline's own price and what that fare includes.
- **Tracks prices** on a schedule and sends Discord alerts when an airline-direct fare beats your best known price.

## How it works

```mermaid
flowchart LR
  UI[Next.js dashboard] --> API[FastAPI]
  CLI[Typer CLI] --> S
  API --> S[Search and ranking]
  J[Scheduler] --> S
  S --> F[Google Flights via Fli]
  S --> V[SerpApi seller check]
  S --> DB[(SQLite)]
  J --> D[Discord alerts]
```

One process serves the dashboard, the API and the scheduler. A few decisions worth a look:

| Decision | Where |
|---|---|
| A failed search is a `SOURCE_ERROR`, never "no flights" | [`search.py`](src/flightlens/search.py), [`fli_provider.py`](src/flightlens/providers/fli_provider.py) |
| Paid checks run only when a price moved or the last check is old, within a monthly budget and reserve | [`recheck.py`](src/flightlens/recheck.py), [`budget.py`](src/flightlens/budget.py) |
| Requests are spaced 2–4 seconds apart, after bursts of searches were throttled | [`fli_provider.py`](src/flightlens/providers/fli_provider.py) |
| Fares rejected only for a missing carry-on still get checked, because a higher fare may include one | [`verifier.py`](src/flightlens/verify/verifier.py) |
| When hosted, sign-in fails closed: missing settings block access instead of allowing it | [`auth.py`](src/flightlens/web/auth.py) |

What I learned about each data source is in [docs/providers.md](docs/providers.md).

## Run it

You need Python 3.12+, [uv](https://docs.astral.sh/uv/) and Node 24.

```bash
uv sync
(cd web && npm ci && npm run build)
uv run flightlens import config/trips.example.yaml
uv run flightlens serve          # http://127.0.0.1:8000
```

Searching needs no key. For seller checks and alerts, copy `.env.example` to `.env` and add a [SerpApi](https://serpapi.com) key or a Discord webhook URL.

Or with Docker, which also needs a `.env` file:

```bash
cp .env.example .env
docker compose up -d --build
```

From the command line:

```bash
uv run flightlens trips
uv run flightlens search example-long-weekend --all       # include rejected options and why
uv run flightlens verify example-long-weekend --top 3     # confirm sellers (uses SerpApi searches)
uv run flightlens history example-long-weekend
```

## Tests

```bash
uv run pytest
uvx ruff check src tests
```

The tests run offline. Their routes, flight numbers and fares are invented.

## Good to know

- Trips and settings live in a local SQLite database that is never committed. An export holds your travel plans, so keep it private.
- The server binds to localhost. Don't expose it without sign-in: anyone who can reach the API can edit trips and spend your SerpApi searches.
- The carry-on table in `config/carry_on.yaml` is a best effort. Check the airline's page before you book.
- FlightLens never books anything or stores airline logins.
- This is a personal project for personal use. It reads Google Flights through [Fli](https://github.com/punitarani/fli), an unofficial library that can break at any time, and isn't affiliated with Google or any airline.
