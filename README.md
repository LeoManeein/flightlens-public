# FlightLens

Flight search that ranks trips by what they really cost: the fare, the vacation days they use, and how long you get to stay.

**[Try the demo](https://flightlens.leomaneein.com/demo/)** (the real interface on invented flights and prices) · [Case study](https://leomaneein.com/work/flightlens/)

![Trip results ranked by value, with prices confirmed at the airline shown apart from search prices](docs/screenshot.png)

![A trip with three stops: the cheapest ways to spend the nights, and one flight opened to show its other choices and price history](docs/several-stops.png)

## What it does

- **Searches every date pair** of a flexible trip, as round trips and as two separate one-ways. A trip can be a weekend, any length from 1 to 90 nights, or one way, in the months you choose.
- **Makes the most of a holiday.** Pick one and it compares every trip of 4 to 9 nights around it, including leaving after work.
- **Shows a price calendar when there are too many dates to search.** Google's price estimates help you choose which to search in full. They have no flights, so they are never shown as a price to book or used in an alert.
- **Searches by city.** Pick New York and it covers JFK, LaGuardia and Newark in one search. Leave out airports you don't want, or add another city. A trip may fly home to a different airport if that's better, unless you say no.
- **Plans trips with several stops.** Say where you want to stay and the fewest nights in each place. It searches every flight from home and back, then finds the cheapest days, and the cheapest order if you allow any. Each flight can have an exact day, a range of days, or any day that fits. Each is its own ticket, except that the first and last can be a round trip. Open any flight to see that day's other choices and what it cost in each search. Flights from home, between stops and home can each have their own times.
- **Watches the flights you like.** On a round trip, one way or with several stops, watch the exact flights you are looking at, or confirm only those, even if they aren't the cheapest. Scheduled runs confirm watched flights first. With several stops, you also get an alert when the watched plan's confirmed total drops.
- **Applies your rules:** departure and arrival windows, stops, duration, carry-on, the airlines you'll fly, and minimum time at the destination. Rejected options stay visible with the reason.
- **Ranks by value**, not only price:

  ```
  effective cost = fare + (PTO days × your cost per day) − (days there × your value per day)
  ```

  Weekends, public holidays and your own days off don't use PTO.
- **Lets you pick the flights.** Choose a departing and a return flight, and see what that pair cost in each earlier search.
- **Says why a date has no price:** which rule hides the flights it found, and the one change that would show some.
- **Confirms the seller.** A search price may come from an agency or leave out a bag, so shortlisted options are checked for the airline's own price and what that fare includes.
- **Reads the whole flight list.** Google first shows only part of it: 9 of 126 flights in one test. If you loosen a rule that was part of the last search, the page says a new search is needed.
- **Fills in the trip form from a description** (optional), including trips with several stops. The assistant uses the OpenAI API. It only proposes values, and you save the trip.
- **Keeps going when the free search fails.** Scheduled runs can fill the gaps with a few paid searches, inside the same budget.
- **Can be shared with invited friends** when hosted. Each person has their own database, and friends search with their own SerpApi key.
- **Tracks prices** on a schedule and alerts you by email or Discord when an airline-direct fare beats your best known price, for trips with several stops too. The email shows the price history.

## How it works

```mermaid
flowchart LR
  UI[Next.js dashboard] --> API[FastAPI]
  CLI[Typer CLI] --> S
  API --> S[Search and ranking]
  J[Scheduler] --> S
  S --> F[Google Flights via Fli]
  S --> V[SerpApi seller check and backup]
  S --> DB[(SQLite)]
  J --> D[Email and Discord alerts]
```

One process serves the dashboard, the API and the scheduler. A few decisions worth a look:

| Decision | Where |
|---|---|
| A failed search is a `SOURCE_ERROR`, never "no flights" | [`search.py`](src/flightlens/search.py), [`fli_provider.py`](src/flightlens/providers/fli_provider.py) |
| Paid checks run only when a price moved or the last check is old, within a monthly budget and reserve | [`recheck.py`](src/flightlens/recheck.py), [`budget.py`](src/flightlens/budget.py) |
| Paid searches stand in for failed free ones, up to a limit | [`serpapi_provider.py`](src/flightlens/providers/serpapi_provider.py) |
| The language model never touches prices or ranking: it proposes form values, and code checks each one | [`assistant.py`](src/flightlens/assistant.py) |
| Requests are spaced 2–4 seconds apart, after bursts of searches were throttled | [`fli_provider.py`](src/flightlens/providers/fli_provider.py) |
| Fares rejected only for a missing carry-on still get checked, because a higher fare may include one | [`verifier.py`](src/flightlens/verify/verifier.py) |
| When hosted, sign-in fails closed: missing settings block access instead of allowing it | [`auth.py`](src/flightlens/web/auth.py) |
| Each person's trips are in a separate file, picked by the email they signed in with | [`accounts.py`](src/flightlens/accounts.py) |
| A paid search plans which dates fit its limit first. The rest are "not searched", never "no flights" | [`search.py`](src/flightlens/search.py) |
| A second, plain version of every rule is compared with the app on invented trips | [`test_accuracy_independent.py`](tests/test_accuracy_independent.py) |
| Loosening a rule that was part of the search asks for a new one, because the old one left flights out | [`asked.py`](src/flightlens/asked.py) |
| Whether a carry-on is included depends on the airline and the route | [`carry_on.py`](src/flightlens/carry_on.py), [`carry_on.yaml`](config/carry_on.yaml) |

What I learned about each data source is in [docs/providers.md](docs/providers.md).

## Run it

You need Python 3.12+, [uv](https://docs.astral.sh/uv/) and Node 24.

```bash
uv sync
(cd web && npm ci && npm run build)
uv run flightlens import config/trips.example.yaml
uv run flightlens serve          # http://127.0.0.1:8000
```

Most searches need no key. For seller checks, the price calendar and alerts, copy `.env.example` to `.env` and add a [SerpApi](https://serpapi.com) key, a Discord webhook URL, or a Resend key for email.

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

## Make it yours

Everything personal lives in two places that git ignores: `.env` for keys and `data/` for the database. A fork of this repo is public, so keep it that way.

**1. Get your copy.** Fork the repo on GitHub, then:

```bash
git clone https://github.com/<your-username>/<your-fork>.git
cd <your-fork>
cp .env.example .env
```

Install and start it as shown in [Run it](#run-it). Skip the `import` line if you don't want the example trips.

**2. Add keys (all optional).** Put them in `.env`, then restart the app.

| Key | What it adds | Where to get it |
|---|---|---|
| `SERPAPI_API_KEY` | Seller checks (the airline's own price and what the fare includes), the price calendar, round trips over 31 nights, and backup searches | Create an account at [serpapi.com](https://serpapi.com), then copy the key from [Manage API key](https://serpapi.com/manage-api-key) |
| `OPENAI_API_KEY` | The trip assistant. Your messages, the form and your trip names go to OpenAI | [platform.openai.com/api-keys](https://platform.openai.com/api-keys) |
| `DISCORD_WEBHOOK_URL` | Price alerts | In Discord: channel settings → Integrations → Webhooks → New Webhook → Copy Webhook URL |
| `RESEND_API_KEY` and `FLIGHTLENS_EMAIL_FROM` | Price alerts by email, once you turn them on under **Settings → Flight alerts** | [resend.com](https://resend.com): verify a domain you own, create a key that can only send, and use an address on that domain as the sender |

Without them, most searches and the ranking still work. The monthly limit comes from your SerpApi plan. To use less, set your own under **Settings → SerpApi budget**. Use **Send test alert** to check Discord.

**3. Set your preferences** on the Settings page:

- **Defaults for new trips & quotes:** home airport, stops, carry-on, what a PTO day costs you and what an extra day away is worth.
- **Work calendar:** your country and state, extra days off, and holidays you work.

Then use **New trip** to add your route, dates and time windows. Turn on tracking for a trip to search it daily while the app is running.

**4. Look after your data.** There is no database to set up. FlightLens creates a SQLite file at `data/flightlens.db` the first time it runs (with Docker, in the `flightlens-data` volume).

- **Back up trips and settings:** Settings → Backup & move, or `uv run flightlens export`. This leaves out price history and prices you recorded.
- **Back up everything:** stop the app and copy the `data/` folder.
- **Start over:** stop the app and delete the `data/` folder. This can't be undone.

**5. Hosting it (optional).** The app has no login of its own. It's built to sit behind [Cloudflare Access](https://developers.cloudflare.com/cloudflare-one/), which handles sign-in. With Docker, add these to `.env`:

```bash
# Refuse requests that didn't sign in
FLIGHTLENS_REQUIRE_ACCESS=1
CF_ACCESS_TEAM_DOMAIN=your-team.cloudflareaccess.com
CF_ACCESS_AUD=your-application-audience-tag
# The email you sign in with. Without it nobody gets in
FLIGHTLENS_OWNER_EMAIL=you@example.com
# Only if you invite friends: encrypts their SerpApi keys. Make one with `openssl rand -hex 32`
FLIGHTLENS_KEY_ENCRYPTION_SECRET=
# Used for links in alerts
FLIGHTLENS_PUBLIC_URL=https://flights.example.com
# Time zone for scheduled searches
TZ=America/New_York
```

Then point a Cloudflare Tunnel at `http://localhost:8000`. If the team domain, audience tag or owner email is missing, every page except `/health` is refused.

To invite a friend, add their email on the **Admin** page and to your Cloudflare Access policy. They sign in, add their own SerpApi key, and see only their own trips.

**6. Search from home (optional, macOS).** Google often answers a hosted server with blank pages, but not a home connection. `flightlens home` runs on your Mac, picks up the server's free searches and sends the results back. In Cloudflare, create a service token and add a Service Auth policy for it to the app. Set `FLIGHTLENS_URL`, `HOME_ACCESS_CLIENT_ID` and `HOME_ACCESS_CLIENT_SECRET` in the Mac's `.env`, then run `scripts/home_search.sh install`. The token can only reach the home search routes. A server with `FLIGHTLENS_REQUIRE_ACCESS=1` never contacts Google itself. If the Mac is asleep when a scheduled search is due, the search waits until it has been connected for a minute and a half. After almost 6 hours it uses the SerpApi backup instead, within its limit.

## Tests

```bash
uv run pytest
uvx ruff check src tests
```

The tests run offline. Their routes, flight numbers and fares are invented.

## Good to know

- Trips and settings live in a local SQLite database that is never committed. An export holds your travel plans, so keep it private.
- The server binds to localhost. Don't expose it without sign-in: anyone who can reach the API can edit trips and spend your SerpApi searches.
- Airports come from [OurAirports](https://ourairports.com/data/) (public domain), and the font is Geist (SIL Open Font License).
- The carry-on rules in `config/carry_on.yaml` list the day and the airline page each was checked. They can change, so look at the airline's page before you book.
- FlightLens never books anything or stores airline logins.
- This is a personal project for personal use. It reads Google Flights through [Fli](https://github.com/punitarani/fli), an unofficial library that can break at any time, and isn't affiliated with Google or any airline.

## License

[MIT](LICENSE)
