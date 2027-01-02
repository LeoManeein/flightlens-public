"""FastAPI backend for the dashboard. Serves /api/* and the exported Next.js UI at /.

Local-only by default (bind 127.0.0.1). Before exposing it on a domain, put it behind Cloudflare
Access (see web/auth.py): the API can spend SerpApi quota and edit trips.
"""
from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Annotated, Literal

import jwt
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from flightlens import accounts, allowance, assistant, flexible, home, keys, offsite, services, tour
from flightlens.airports import airport_name, cities, place, unsearchable
from flightlens.asked import needs_search
from flightlens.budget import BudgetSettings
from flightlens.config import NAME_MAX, TOUR_ROUTE, DateSpec, TourConfig, TripConfig
from flightlens.dates import expand_date_pairs
from flightlens.filters import Evaluation, evaluate_offer
from flightlens.flights import Flights, latest_checks, oneway_checks
from flightlens.links import booking_links
from flightlens.models import CarryOn, CashOffer, Itinerary, SearchOutcome, hours_there
from flightlens.ruled_out import ruled_out
from flightlens.search import PARTLY
from flightlens.summary import RECENT_RUNS, job_summary, pick, run_prices, tour_job, tour_overview, trip_summary
from flightlens.watch import matches_watch
from flightlens.workdays import WorkCalendar

log = logging.getLogger(__name__)
HOME_ROUTES = re.compile(r"/api/home/(next|searches/[0-9a-f]{32})")  # all a service token may reach
UI_DIR = Path(__file__).parents[3] / "web" / "out"


class PlanIn(BaseModel):
    """A plan of a trip with several stops as its page shows it."""
    plan: str = Field(max_length=120)
    tickets: list[Annotated[str, Field(max_length=800)]] = Field(min_length=1, max_length=8)

    def picked(self) -> services.PickedPlan:
        return services.PickedPlan(self.plan, tuple(self.tickets))


class FlightsIn(BaseModel):
    """The flights on the page of a round trip or a one-way trip, and how to buy them."""
    flights: str = Field(max_length=800)
    ticketing: Literal["single_ticket", "separate_tickets"]

    def picked(self) -> services.PickedFlights:
        return services.PickedFlights(self.flights, self.ticketing)


class JobRequest(BaseModel):
    kind: Literal["search", "verify", "track"] = "track"
    verify_top: int | None = None
    max_calls: int | None = None
    selection: PlanIn | FlightsIn | None = None  # with "verify": confirm this plan or these flights, not the best ones


class TourForm(BaseModel):
    origin: str
    tour: TourConfig


class InviteIn(BaseModel):
    email: str


class KeyIn(BaseModel):
    key: str


class EmailAlertsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    on: bool
    to: str | None = None  # only the owner may say


class RenameIn(BaseModel):
    name: str


class AssistantLimitIn(BaseModel):
    limit: float = Field(ge=0, le=allowance.MAX_LIMIT, allow_inf_nan=False)


class QuoteIn(BaseModel):
    depart: date
    ret: date
    price: float = Field(gt=0, allow_inf_nan=False)  # the lowest one is the price to beat, so a wrong one silences alerts
    seller: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    note: str | None = None
    flights: str | None = None   # e.g. "WS100 WS200 / AC300 AC400"

    @model_validator(mode="after")
    def _back_after_leaving(self) -> QuoteIn:
        if self.ret < self.depart:
            raise ValueError("the return is before the departure")
        return self


def itinerary_json(it: Itinerary) -> dict:
    return {"origin": it.origin, "destination": it.destination, "depart": it.depart.isoformat(),
            "arrive": it.arrive.isoformat(), "stops": it.stops, "duration_min": it.duration_min,
            "flights": [s.code for s in it.segments], "via": [s.destination for s in it.segments[:-1]],
            "carriers": it.carriers, "summary": it.summary()}


def offer_json(o: CashOffer) -> dict:
    return {"price": o.price, "currency": o.currency, "ticketing": o.ticketing, "provider": o.provider,
            "observed_at": o.observed_at.isoformat(), "seller": o.seller, "seller_name": o.seller_name,
            "carriers": o.carriers, "key": o.key, "itineraries": [itinerary_json(i) for i in o.itineraries],
            "links": booking_links(o)}


STAMPS = {"at", "checked_at", "created_at", "finished_at", "invited_at", "last_run", "last_search", "last_seen", "observed_at",
          "sent_at", "started_at", "signed_in_at"}


def with_zone(value, key: str = ""):
    """Saved times are the server's local time without saying so. Add its offset, so "2 hours ago" is right in a browser in
    another time zone. Flight times keep their own names (depart, arrive) and stay airport-local."""
    if isinstance(value, dict):
        return {k: with_zone(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [with_zone(v) for v in value]
    if key in STAMPS and isinstance(value, str) and "T" in value:
        return datetime.fromisoformat(value).astimezone().isoformat()
    return value


class ZonedJSON(JSONResponse):
    def render(self, content) -> bytes:
        return super().render(with_zone(content))


def partly_priced(s, run_id: int) -> int:
    return s.db.execute("SELECT COUNT(*) FROM searches WHERE run_id = ? AND error = ?", (run_id, PARTLY)).fetchone()[0]


def checks_for(s, t: TripConfig, one_way: bool = False) -> list[dict]:
    return services.check_rows(s, t.name, t, one_way)


def beat_json(s, t: TripConfig) -> dict | None:
    return services.best_known(s, t, datetime.now())


def evaluation_json(e: Evaluation) -> dict:
    v = e.value
    return {**offer_json(e.offer), "carry_on": e.carry_on, "reasons": e.reasons,
            "pto_days": v.pto_days if v else None, "stay_hours": round(v.stay_hours, 1) if v and v.stay_hours else None,
            "days_there": v.days_there if v else None,
            "effective_cost": v.effective_cost if v else None}


def _same_origin(request: Request) -> bool:
    origin = request.headers.get("origin") or request.headers.get("referer")
    if not origin:
        return True  # non-browser clients (curl through Access) send no Origin
    from urllib.parse import urlsplit
    return urlsplit(origin).netloc == request.url.netloc


def mine(request: Request) -> services.Paths:
    """The signed-in person's data. On the server the sign-in check has set it, or this fails; it never falls back to
    the owner's."""
    app = request.app.state
    return request.state.paths if app.require_access else app.owner


def owner_only(request: Request) -> None:
    if mine(request).person:
        raise HTTPException(403, "Only the owner can do this.")


def require_key(paths: services.Paths) -> None:
    if services.needs_key(paths):
        raise HTTPException(409, "Add your SerpApi key first. It’s free and takes a few minutes.")


Mine = Annotated[services.Paths, Depends(mine)]
OWNER_ONLY = [Depends(owner_only)]


def create_app(owner: services.Paths, *, scheduler=None, submit: Callable[..., None] | None = None,
               dev_cors: bool = False, require_access: bool = False, verifier=None, owner_email: str | None = None) -> FastAPI:
    """require_access (server): every route but /health needs a valid Cloudflare Access JWT, and
    writes must be same-origin. The verified email decides whose data a request opens: the owner's or an invited
    friend's (accounts.py); any other email is refused. Fails closed: required but unconfigured → 503, never an open 200.

    Routes get their data only through `paths: Mine`. There is deliberately no plain `paths` here to fall back on."""
    owner_email = accounts.normal(owner_email or "")

    app = FastAPI(title="FlightLens", docs_url="/api/docs", openapi_url="/api/openapi.json",
                  default_response_class=ZonedJSON)
    app.state.owner, app.state.require_access = owner, require_access

    if require_access:
        @app.middleware("http")
        async def access_gate(request: Request, call_next):
            if request.url.path == "/health":
                return await call_next(request)
            if verifier is None or not owner_email:
                return Response("Sign-in is not configured; refusing to serve.", status_code=503)
            token = request.headers.get("Cf-Access-Jwt-Assertion") or request.cookies.get("CF_Authorization")
            if not token:
                return Response("Sign in through Cloudflare Access.", status_code=403)
            try:
                request.state.identity = verifier.verify(token)
            except (jwt.PyJWTError, jwt.PyJWKClientError):
                return Response("Access token rejected.", status_code=403)
            if email := accounts.normal(request.state.identity.get("email") or ""):
                person = owner if email == owner_email else accounts.sign_in(owner, email)
                if person is None:
                    return Response("This email isn't invited to FlightLens.", status_code=403)
                request.state.paths = person
            elif HOME_ROUTES.fullmatch(request.url.path):
                request.state.paths = owner  # the owner's own helper
            else:
                return Response("This token only runs home searches.", status_code=403)
            if request.method not in ("GET", "HEAD") and not _same_origin(request):
                return Response("Cross-site request refused.", status_code=403)
            return await call_next(request)
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="flightlens-job")
    submit = submit or (lambda fn, *a, **kw: pool.submit(fn, *a, **kw))
    if dev_cors:
        app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
                           allow_methods=["*"], allow_headers=["*"])

    def trip_or_404(paths: services.Paths, s, name: str) -> TripConfig:
        t = services.all_trips(s, paths).get(name)
        if t is None:
            raise HTTPException(404, f"unknown trip {name!r}")
        return t

    def reload_schedule():
        if scheduler:
            scheduler.reload()

    @app.get("/health")
    def health():
        return {"ok": True}

    # ---- people --------------------------------------------------------------------------------
    @app.get("/api/me")
    def me(paths: Mine, request: Request):
        email = request.state.identity["email"] if require_access else None
        mail = services.email_alerts_status(paths)
        return {"email": email, "email_alerts": mail["on"] if mail["available"] else None,
                "offer_email": bool(paths.person and mail["available"] and not mail["answered"]),
                "role": "friend" if paths.person else "owner", "needs_key": services.needs_key(paths),
                "has_trips": bool(services.all_trips(services.open_store(paths), paths))}

    @app.put("/api/settings/serpapi-key")
    def put_key(paths: Mine, body: KeyIn):
        """Tests a friend's key before saving it. Only facts about the plan come back, never the key."""
        from flightlens.verify.serpapi import KeyRejected, SerpApiError
        if not paths.person:
            raise HTTPException(403, "The owner's key is set on the server.")
        key = body.key.strip()
        if not keys.LOOKS_LIKE_A_KEY.fullmatch(key):
            raise HTTPException(422, "That doesn’t look like a SerpApi key. "
                                     "Copy the long code of letters and numbers, not the page’s address.")
        if not keys.can_save():
            raise HTTPException(503, "Keys can’t be saved yet: FlightLens’s owner has to finish setting up the server.")
        try:
            return services.save_serpapi_key(paths, key)
        except PermissionError:
            raise HTTPException(403, "This email isn't invited to FlightLens.") from None
        except KeyRejected:
            raise HTTPException(422, "SerpApi didn’t accept that key. "
                                     "Copy it again and check that your SerpApi account is active.") from None
        except SerpApiError as e:
            raise HTTPException(502, f"SerpApi couldn’t be reached to test the key ({e}). Nothing was changed. Try again soon.") from None

    @app.delete("/api/settings/serpapi-key")
    def delete_key(paths: Mine):
        if not paths.person:
            raise HTTPException(403, "The owner's key is set on the server.")
        keys.forget(services.open_store(paths))
        return {"deleted": True}

    def people_json() -> list[dict]:
        out = []
        for p in accounts.people(owner):
            theirs = replace(owner, person=p["id"])
            ai = allowance.status(theirs)
            out.append(p | services.person_status(theirs) | {"assistant_used": ai["used"], "assistant_limit": ai["limit"]})
        return out

    @app.get("/api/people", dependencies=OWNER_ONLY)
    def list_people():
        return people_json()

    @app.get("/api/backup", dependencies=OWNER_ONLY)
    def backup_status():
        return offsite.status(owner)

    @app.post("/api/people", dependencies=OWNER_ONLY)
    def invite_person(body: InviteIn):
        if accounts.normal(body.email) == owner_email:
            raise HTTPException(422, "That's your own email.")
        try:
            accounts.invite(owner, body.email)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        reload_schedule()  # someone invited again may have trips
        return people_json()

    @app.delete("/api/people/{person_id}", dependencies=OWNER_ONLY)
    def remove_person(person_id: str):
        if not services.remove_friend(replace(owner, person=person_id)):
            raise HTTPException(404, "unknown person")
        reload_schedule()
        return people_json()

    @app.put("/api/people/{person_id}/assistant", dependencies=OWNER_ONLY)
    def limit_assistant(person_id: str, body: AssistantLimitIn):
        """The most this friend may use of the owner's OpenAI key in a month, in dollars. 0 turns it off for them."""
        theirs = replace(owner, person=person_id)
        if not accounts.is_active(theirs):
            raise HTTPException(404, "unknown person")
        allowance.set_limit(theirs, body.limit)
        return people_json()

    # ---- trips ---------------------------------------------------------------------------------
    @app.get("/api/trips")
    def list_trips(paths: Mine):
        s = services.open_store(paths)
        out, cal = [], services.work_calendar(s)
        latest_jobs = {}
        for j in s.job_runs(limit=200):
            latest_jobs.setdefault(j["trip"], j)
        for t in services.all_trips(s, paths).values():
            # Same rule as the trip page: only checks on flights the latest search lists, not below today's lowest fare.
            res, among = trip_results(paths, t.name), s.runs_for(t)
            run = res["run"]
            best = s.db.execute("SELECT MIN(price) FROM offers WHERE run_id = ? AND passes = 1", (run["id"],)).fetchone()[0] \
                if run else None
            ver = min((p["verified"]["price"] for p in res["pairs"] if p["verified"]), default=None)
            out.append({"trip": t.to_json(), "last_search": run["started_at"] if run else None, "best_price": best,
                        "price_to_beat": beat_json(s, t),
                        "best_verified_price": ver, "last_job": latest_jobs.get(t.name), "search_cost": services.run_cost(s, paths, t),
                        **trip_summary(s.db, t, res, among, cal)})
        return out

    @app.get("/api/trips/{name}")
    def get_trip(paths: Mine, name: str):
        return trip_or_404(paths, services.open_store(paths), name).to_json()

    def check_length(name: str) -> None:
        """Only for a new name: a longer one saved before the limit keeps working."""
        if len(name) > NAME_MAX:
            raise HTTPException(422, f"A trip name can have up to {NAME_MAX} characters.")

    @app.put("/api/trips/{name}")
    def put_trip(paths: Mine, name: str, body: dict, request: Request):
        body = {**body, "name": name}
        try:
            trip = TripConfig.model_validate(body)
        except ValidationError as e:
            raise HTTPException(422, json.loads(e.json(include_url=False))) from None
        if problem := unsearchable(trip.origins) or unsearchable(trip.destinations):
            raise HTTPException(422, problem)
        if trip.tour:
            if problem := next((w for p in trip.tour.places if (w := unsearchable(p.place.split(",")))), None):
                raise HTTPException(422, problem)
        elif both := set(trip.origins) & set(trip.destinations):
            raise HTTPException(422, f"{', '.join(sorted(both))} can't be both where you leave from and where you go")
        s = services.open_store(paths)
        try:
            trip = flexible.settle(trip, bool(paths.person), services.work_calendar(s))
        except (ValueError, OverflowError) as e:
            raise HTTPException(422, str(e) if isinstance(e, ValueError) else "a date is out of range") from None
        if name not in services.all_trips(s, paths):
            require_key(paths)
            check_length(name)
        create_only = request.headers.get("if-none-match") == "*"
        if create_only:
            services.all_trips(s, paths)  # make seed trips visible before checking for a conflict
        if not s.save_trip(trip, create_only=create_only):
            raise HTTPException(412, f"A trip named {name!r} already exists. Choose a different name.")
        services.keep_estimates(s, trip)
        reload_schedule()
        return trip.to_json()

    @app.post("/api/trips/{name}/rename")
    def rename_trip(paths: Mine, name: str, body: RenameIn):
        new = body.name.strip().lower().replace(" ", "-")
        if not new:
            raise HTTPException(422, "name is required")
        s = services.open_store(paths)
        trip_or_404(paths, s, name)
        if new != name:
            check_length(new)
        try:
            s.rename_trip(name, new)
        except ValueError as e:
            raise HTTPException(409, str(e)) from None
        reload_schedule()
        return trip_or_404(paths, s, new).to_json()

    @app.get("/api/airports")
    def airports(response: Response):
        """Every city with its airports, for the trip form's search."""
        response.headers["Cache-Control"] = "private, max-age=86400"
        return cities()

    @app.post("/api/trip-dates")
    def trip_dates(paths: Mine, dates: DateSpec):
        """The trips these dates would search, for the form's live list. Same code as the search. With flexible dates, also how
        many there are, whether that is few enough to search in full, and what it costs (flexible.plan)."""
        cal = services.work_calendar(services.open_store(paths))
        try:
            if dates.flex:
                return flexible.plan(dates, bool(paths.person), cal)
            plain = set(expand_date_pairs(dates.model_copy(update={"extend_through_holidays": False}), cal=cal))
            pairs = expand_date_pairs(dates, cal=cal)
        except OverflowError:
            raise HTTPException(422, "a date is out of range") from None
        return {"trips": [{"depart": dep.isoformat(), "ret": ret.isoformat(),
                           "long_weekend": None if (dep, ret) in plain else cal.holiday_name(ret) or "Long weekend"}
                          for dep, ret in pairs]}

    @app.post("/api/price-estimates")
    def price_estimates(paths: Mine, body: dict):
        """What each of a trip's flexible dates costs by Google's price calendar. Uses paid searches (the number is on the button).
        Nothing is saved but the answers, which the trip keeps once it is saved."""
        try:
            trip = TripConfig.model_validate({**body, "name": body.get("name") or "new"})
        except ValidationError as e:
            raise HTTPException(422, json.loads(e.json(include_url=False))) from None
        if not trip.dates.flex or trip.tour or not trip.origins or not trip.destinations:
            raise HTTPException(422, "choose where and when first")
        if problem := unsearchable(trip.origins) or unsearchable(trip.destinations):
            raise HTTPException(422, problem)
        require_key(paths)
        s, today = services.open_store(paths), date.today()
        cal = services.work_calendar(s)
        if why := flexible.plan(trip.dates, bool(paths.person), cal, today)["problem"]:
            raise HTTPException(422, why)
        if not services.serpapi_key(paths):
            raise HTTPException(409, "Price estimates need SerpApi, which isn't set up here.")
        services.refresh_usage(s, paths)
        need, left = len(flexible.calendar_asks(trip.dates, today, cal)), services.current_budget(s, paths).manual_available
        if need > left:
            raise HTTPException(409, f"This takes {need} paid searches, and {left} are left this month.")
        client = services.serp_client(s, paths, need, "estimates:form")
        try:
            got = services.get_estimates(trip, client, cal, today)
        except services.EstimatesFailed as e:
            log.warning("price estimates failed: %s", e)
            raise HTTPException(502, "Couldn't get price estimates right now. That doesn't mean there are no flights.") from None
        return {**flexible.for_form(trip, got, cal, today), "used": client.calls}

    @app.get("/api/trips/{name}/price-estimates")
    def saved_estimates(paths: Mine, name: str):
        """The estimates a trip already has, to open its form with. Free. Null: none for its dates and rules."""
        s = services.open_store(paths)
        trip = trip_or_404(paths, s, name)
        got = services.saved_estimates(s, trip)
        return got and flexible.for_form(trip, got, services.work_calendar(s), date.today())

    @app.post("/api/tour-plan")
    def tour_plan(paths: Mine, form: TourForm):
        """What a trip with several stops would search, for the form's live count. Same code as the search."""
        t = TripConfig.model_construct(origin=form.origin, tour=form.tour)  # not checked yet: that is what `problem` is for
        why, total = tour.problem(t), tour.nights_to_spend(t)
        need = [] if why else tour.searches(t, date.today())
        stays, left_out = (None, []) if why else tour.outlook(t)
        return {"searches": None if why else len(need), "paid": None if why else sum(h.paid for h in need),
                "plans": None if why else len(tour.plans(t)), "nights": total, "spare": total - tour.asked_nights(t), "problem": why,
                "stays": stays, "left_out": left_out}

    @app.post("/api/trip-assistant")
    def trip_assistant(paths: Mine, body: assistant.ChatRequest):
        """Chat beside the trip form: returns proposed field changes. Nothing is saved here."""
        client = assistant.make_client(services.openai_key(paths))
        still = " The form still works without it."
        if client is None:
            raise HTTPException(503, (assistant.UNAVAILABLE if paths.person else
                                      "The assistant isn't set up: add OPENAI_API_KEY.") + still)
        try:
            with client:
                return services.ask_assistant(paths, client, body)
        except services.AllowanceUsed:
            off = not services.assistant_status(paths)["available"]
            raise HTTPException(429, ("The assistant is turned off for you." if off else
                                      "You’ve used this month’s AI help. It starts again on the 1st.") + still) from None
        except assistant.TooLong as e:
            raise HTTPException(422, f"{e}{still}") from None
        except assistant.AssistantError as e:
            raise HTTPException(502, (e.for_friend if paths.person else str(e)) + still) from None

    @app.get("/api/trip-assistant")
    def assistant_status(paths: Mine):
        return services.assistant_status(paths)

    @app.get("/api/settings/defaults")
    def get_defaults(paths: Mine):
        from flightlens.settings import Defaults
        d = Defaults.load(services.open_store(paths), friend=bool(paths.person))
        return {"defaults": d.model_dump(mode="json"), "new_trip": d.new_trip()}

    @app.put("/api/settings/defaults")
    def put_defaults(paths: Mine, body: dict):
        from flightlens.settings import Defaults
        try:
            d = Defaults.model_validate(body)
        except ValidationError as e:
            raise HTTPException(422, json.loads(e.json(include_url=False))) from None
        d.save(services.open_store(paths))
        return d.model_dump(mode="json")

    @app.get("/api/export")
    def export_all(paths: Mine):
        from flightlens.settings import export_bundle
        s = services.open_store(paths)
        services.all_trips(s, paths)  # make sure a fresh install's seed is included
        return export_bundle(s)

    @app.post("/api/import")
    def import_all(paths: Mine, bundle: dict):
        from flightlens.settings import import_bundle
        if bundle.get("trips"):
            require_key(paths)
        try:
            summary = import_bundle(services.open_store(paths), bundle)
        except ValidationError as e:
            raise HTTPException(422, json.loads(e.json(include_url=False))) from None
        reload_schedule()
        return summary

    @app.get("/api/alerts")
    def alerts(paths: Mine, limit: int = 30):
        return {"alerts": services.open_store(paths).recent_alerts(limit), "webhook_configured": bool(services.discord_url(paths)),
                "email": services.email_alerts_status(paths)}

    @app.put("/api/alerts/email")
    def put_email_alerts(paths: Mine, body: EmailAlertsIn):
        """Turn your own alert emails on or off. The owner says where theirs go; a friend's go to the invited address."""
        status, to = services.email_alerts_status(paths), (body.to or "").strip()
        if paths.person and body.to is not None:
            raise HTTPException(422, "Emails go to the address you were invited with.")
        if body.on and not paths.person and not accounts.EXACT_EMAIL.fullmatch(to):
            raise HTTPException(422, "Enter one full email address, like name@example.com.")
        if body.on and not status["available"]:
            raise HTTPException(503, "Emails can’t be sent yet: FlightLens’s owner has to finish setting up the server.")
        services.set_email_alerts(paths, body.on, to if body.on else None)
        return services.email_alerts_status(paths)

    @app.post("/api/alerts/test")
    def test_alert(paths: Mine, by: str = "discord"):
        from flightlens.alerts import Alert, NullNotifier
        if paths.person or by == "email":
            to = services.email_notifier(paths)
            if isinstance(to, NullNotifier):
                raise HTTPException(400, "Turn on email alerts first.")
            if not services.may_test_email(paths, date.today()):
                raise HTTPException(429, "That’s enough test emails for today. Try again tomorrow.")
            if not to.send(Alert(kind="test", title="FlightLens test email", lines=["Price alerts will arrive at this address."],
                                 url=os.environ.get("FLIGHTLENS_PUBLIC_URL"))):
                raise HTTPException(502, f"The email couldn’t be sent ({to.failed}). Try again later.")
            return {"sent": True}
        if not services.discord_url(paths):
            raise HTTPException(400, "DISCORD_WEBHOOK_URL is not set")
        ok = services.notifier_for(paths).send(Alert(kind="test", title="✅ FlightLens test alert",
                                                     lines=["Alerts from FlightLens will arrive in this channel."],
                                                     url=os.environ.get("FLIGHTLENS_PUBLIC_URL")))
        if not ok:
            raise HTTPException(502, "Discord rejected the webhook call; check the URL")
        return {"sent": True}

    @app.get("/api/settings/calendar")
    def get_calendar(paths: Mine, days: int = 120):
        cal = services.work_calendar(services.open_store(paths))
        today = date.today()
        upcoming = [{"date": (today + timedelta(days=i)).isoformat(), "name": cal.holiday_name(today + timedelta(days=i))}
                    for i in range(days) if cal.holiday_name(today + timedelta(days=i))]
        return {"calendar": cal.model_dump(mode="json"), "upcoming": upcoming,
                "worked": [{"date": d.isoformat(), "name": cal.public_holiday(d)} for d in sorted(cal.worked_holidays)]}

    @app.put("/api/settings/calendar")
    def put_calendar(paths: Mine, cal: WorkCalendar):
        try:
            cal.holiday_name(datetime.now().date())  # validates country / subdivision codes
        except NotImplementedError as e:
            raise HTTPException(422, str(e)) from None
        services.open_store(paths).put_setting("calendar", cal.model_dump(mode="json"))
        return cal.model_dump(mode="json")

    @app.delete("/api/trips/{name}")
    def delete_trip(paths: Mine, name: str):
        s = services.open_store(paths)
        trip_or_404(paths, s, name)
        s.delete_trip(name)
        reload_schedule()
        return {"deleted": name}

    # ---- results -------------------------------------------------------------------------------
    @app.get("/api/trips/{name}/results")
    def results(paths: Mine, name: str, rejected: int = 5, full: str | None = None, leave: str | None = None):
        """`full` ("2027-01-15|2027-01-18") lists every flight for those dates instead of the best few. `leave`: only
        flights from this one of the trip's departure airports."""
        trip = trip_or_404(paths, services.open_store(paths), name)
        origins = trip.origins
        out = trip_results(paths, name, rejected, full, leave if leave in origins else None)
        # The price of the best match when each airport is chosen, so the button and the page always agree.
        several = origins if len(origins) > 1 else []
        out["leave_from"] = [{"code": c, **best_price([] if trip.tour else trip_results(paths, name, leave=c)["pairs"])} for c in several]
        out["airport_names"] = {c: airport_name(c, side) for side in (origins, trip.destinations) for c in side}
        return out

    def best_price(pairs: list[dict]) -> dict:
        today = date.today().isoformat()  # a saved search can be older than some of its dates
        picks = [p["pick"] for p in pairs if p["pick"] and p["depart"] >= today]
        best = min(picks, key=lambda k: (k["rank_cost"], k["price"]), default=None)
        return {"price": best and best["price"], "confirmed": bool(best and best["confirmed"])}

    def trip_results(paths: services.Paths, name: str, rejected: int = 5, full: str | None = None, leave: str | None = None) -> dict:
        s = services.open_store(paths)
        t = trip_or_404(paths, s, name)
        run = s.db.execute("SELECT * FROM runs WHERE id = ?", (max(s.runs_for(t), default=0),)).fetchone()
        if not run or t.tour:
            return {**({"tour": tour_overview(services.tour_prices(s, t, paths, recent=RECENT_RUNS))} if t.tour else {}),
                    "run": run and dict(run), "pairs": [], "outbound_only": [], "inbound_only": [], "verifications": [],
                    "reference": [r.model_dump() for r in t.reference_observations],
                    "price_to_beat": beat_json(s, t), "watched": [], "target_price": t.target_price,
                    "partly_priced": partly_priced(s, run["id"]) if run else 0,
                    "estimates": services.other_estimates(s, t, date.today()),
                    "from": place(t.origin), "to": place(t.destination)}
        # Re-evaluate stored offers against the trip's CURRENT rules and calendar, so edits apply at once.
        rules, cal = services.rules(paths), services.work_calendar(s)
        legs = [t.outbound, t.return_]
        asked = services.trip_dates(t, cal)
        pairs = []
        in_search: dict[str, Evaluation] = {}  # "key|ticketing" → the option at its lowest price in the latest search
        for pr in s.db.execute("SELECT * FROM pair_results WHERE run_id = ? ORDER BY depart, ret", (run["id"],)).fetchall():
            if (date.fromisoformat(pr["depart"]), date.fromisoformat(pr["ret"])) not in asked:
                continue
            evals = []
            for r in s.db.execute("SELECT offer FROM offers WHERE run_id = ? AND depart = ? AND ret = ? ORDER BY price",
                                  (run["id"], pr["depart"], pr["ret"])):
                o = CashOffer.model_validate_json(r["offer"])
                if leave and o.itineraries[0].origin != leave:
                    continue
                if f"{o.key}|{o.ticketing}" not in in_search:
                    evals.append(e := evaluate_offer(o, legs, t.prefs, rules, cal))
                    in_search[f"{o.key}|{o.ticketing}"] = e
            passing = sorted((e for e in evals if e.passes), key=lambda e: (e.rank_cost, e.offer.price))
            # Rejected only because the lowest fare has no carry-on: a higher fare fixes it, so these are real candidates.
            needs_fare = sorted((e for e in evals if e.carry_on_blocked and len(e.reasons) == 1),
                                key=lambda e: (e.rank_cost, e.offer.price))
            failing = sorted((e for e in evals if not e.passes and e not in needs_fare), key=lambda e: e.offer.price)
            status = pr["status"]
            if status in ("ok", "partial") and not passing:
                status = "no_match"
            elif status == "no_match" and passing:
                status = "ok"
            if leave and not evals and status == "no_match":
                status = "no_results"  # none from this airport, though others had some
            dep, ret = datetime.fromisoformat(pr["depart"]).date(), datetime.fromisoformat(pr["ret"]).date()
            every = full == f"{pr['depart']}|{pr['ret']}"
            top, few = (None, None) if every else (8, rejected)
            why = ruled_out(failing, legs, t.prefs, rules) if not passing and not needs_fare else None
            if why and why["fix"]:
                why["fix"]["offer"] = offer_json(why["fix"]["offer"])
            pairs.append({
                "depart": pr["depart"], "ret": pr["ret"], "status": status, "errors": json.loads(pr["errors"] or "[]"),
                "depart_holiday": cal.holiday_name(dep), "ret_holiday": cal.holiday_name(ret),
                "options": [evaluation_json(e) for e in passing[:top]],
                "needs_fare": [evaluation_json(e) for e in needs_fare[:few]],
                "rejected": [evaluation_json(e) for e in failing[:few]], "ruled_out": why,
                # The lowest that comes home to the airport it left from, to compare with one that doesn't.
                "same_home_price": min((e.offer.price for e in passing
                                        if e.offer.itineraries[0].origin == e.offer.itineraries[-1].destination), default=None),
                "n_passing": len(passing), "n_needs_fare": len(needs_fare), "n_rejected": len(failing)})
        pairs.sort(key=lambda p: (p["options"][0]["effective_cost"] if p["options"] else float("inf")))
        latest: dict[str, dict] = {}  # newest check per option in the window; older attempts stay in the database
        since = (datetime.now() - services.CHECK_WINDOW).isoformat(timespec="seconds")
        going = ("outbound_results",)
        for o in (o for d in t.outbound_dates for o in services.one_way_offers(s, run["id"], d, going)) if t.one_way else ():
            e, k = evaluate_offer(o, legs[:1], t.prefs, rules), f"{o.key}|{o.ticketing}"
            if k not in in_search or o.price < in_search[k].offer.price:
                in_search[k] = e
        table = "oneway_verifications" if t.one_way else "verifications"
        for r in s.db.execute(f"SELECT * FROM {table} WHERE trip = ? AND (checked_at >= ? OR run_id = ?) ORDER BY id",  # noqa: S608
                              (name, since, run["id"])):
            latest[r["offer_key"] + "|" + json.loads(r["detail"])["offer"]["ticketing"]] = r
        vers = []
        for r in latest.values():
            d = json.loads(r["detail"])
            vo = CashOffer.model_validate(d["offer"])
            if not services.on_route(vo, t) or not vo.flyable or (leave and vo.itineraries[0].origin != leave):
                continue
            if len(vo.itineraries) == 2 and (vo.itineraries[0].depart.date(), vo.itineraries[1].depart.date()) not in asked:
                continue
            if t.one_way and vo.itineraries[0].depart.date() not in t.outbound_dates:
                continue
            if r["verified_price"] is not None:
                vo = vo.model_copy(update={"price": r["verified_price"]})
            ve = evaluate_offer(vo, legs[:len(vo.itineraries)], t.prefs, rules, cal)
            vers.append({"id": r["id"], "checked_at": services.priced_at(r["checked_at"], d), "status": r["status"],
                         "search_price": r["search_price"],
                         "pto_days": ve.value.pto_days, "stay_hours": round(ve.value.stay_hours, 1) if ve.value.stay_hours else None,
                         "days_there": ve.value.days_there,
                         "effective_cost": ve.value.effective_cost if r["verified_price"] is not None else None,
                         "rule_reasons": [x for x in ve.reasons if "carry-on" not in x],
                         "watched": any(matches_watch(vo, w) for w in t.watch),
                         "picked": d.get("picked", False),
                         "verified_price": r["verified_price"], "sellers": r["sellers"], "fares": r["fares"],
                         "carry_on": r["carry_on"], "error": r["error"], "offer": offer_json(CashOffer.model_validate(d["offer"])),
                         "tickets": [{"flights": tk["flights"], "found": tk["found"],
                                      "chosen": tk["chosen"] and {k: v for k, v in tk["chosen"].items() if k != "book"},
                                      "quotes": tk["quotes"]} for tk in d["tickets"]]})
        searches = [dict(r) for r in s.db.execute("SELECT kind, status, error, n_offers FROM searches WHERE run_id = ?", (run["id"],))]
        vers.sort(key=lambda v: (v["effective_cost"] is None, v["effective_cost"] or 0))
        # A check is current only if the latest search still lists those flights and its price is not below their
        # lowest fare today: an airline-direct fare checked below today's lowest fare was priced before a move.
        by_hand: dict[str, Evaluation] = {}  # pairs the search didn't save, but lists both flights of
        for v in vers:
            o, k = v["offer"], f"{v['offer']['key']}|{v['offer']['ticketing']}"
            if k in in_search or len(o["itineraries"]) != 2:
                continue
            days = (date.fromisoformat(it["depart"][:10]) for it in o["itineraries"])
            f = services.latest_flights(s, t, paths, cal, *days)
            same = [x for x in f.tickets(*o["key"].split(" || ")) if x.ticketing == o["ticketing"]] if f else []
            if same:
                by_hand[k] = f.evaluate(same[0], cal)  # the cheapest comes first

        def search_eval(v):
            k = f"{v['offer']['key']}|{v['offer']['ticketing']}"
            return in_search.get(k) or by_hand.get(k)

        def outdated(v):
            e = search_eval(v)
            return v["verified_price"] is not None and e is not None and v["verified_price"] < e.offer.price

        for v in vers:
            e = search_eval(v)
            v["now_search_price"] = e.offer.price if e else None  # None: the latest search does not list these flights
            v["outdated"] = outdated(v)
        by_option = {f"{v['offer']['key']}|{v['offer']['ticketing']}": v for v in vers}
        for p in pairs:
            for o in p["options"] + p["needs_fare"] + p["rejected"]:
                v = by_option.get(f"{o['key']}|{o['ticketing']}")
                o["check"] = {"status": v["status"], "price": v["verified_price"], "fares": v["fares"],
                              "checked_at": v["checked_at"], "outdated": v["outdated"], "search_price": v["search_price"]} if v else None
            ok = [v for v in vers if v["verified_price"] is not None and not v["rule_reasons"]
                  and v["offer"]["itineraries"][0]["depart"][:10] == p["depart"]
                  and v["offer"]["itineraries"][-1]["depart"][:10] == p["ret"]]
            current = [v for v in ok if search_eval(v) and not outdated(v)]
            # A dear pair confirmed by hand isn't what these dates cost, unless the airline asks less than the best search price.
            least = p["options"][0]["effective_cost"] if p["options"] else None
            best = min((v for v in current if not v["picked"] or least is None or (v["effective_cost"] or 0) <= least),
                       key=lambda v: v["verified_price"], default=None)
            p["verified"] = {"price": best["verified_price"], "fares": best["fares"], "checked_at": best["checked_at"],
                             "search_price": search_eval(best).offer.price, "search_carry_on": search_eval(best).carry_on,
                             "carry_on": best["carry_on"], "offer": best["offer"], "links": best["offer"]["links"],
                             **{k: best[k] for k in ("effective_cost", "pto_days", "stay_hours", "days_there")}} if best else None
            older = min((v for v in ok if v not in current), key=lambda v: v["verified_price"], default=None)
            p["older_check"] = {"price": older["verified_price"], "fares": older["fares"], "checked_at": older["checked_at"],
                                "why": f"lowest fare now ${search_eval(older).offer.price:.0f}" if search_eval(older)
                                else "not in latest search",
                                "flights": " / ".join(" ".join(i["flights"]) for i in older["offer"]["itineraries"]),
                                "in_search": search_eval(older) is not None, "carry_on": older["carry_on"],
                                "offer": older["offer"], "links": older["offer"]["links"]} \
                if older and (not best or older["verified_price"] < best["verified_price"]) else None
            p["pick"] = pick(p)
        # Rank date pairs by their best value, using the airline-direct price where one was checked.
        def pair_value(p):
            vals = [o["effective_cost"] for o in p["options"][:1] if o["effective_cost"] is not None]
            if p["verified"] and p["verified"]["effective_cost"] is not None:
                vals.append(p["verified"]["effective_cost"])
            return min(vals, default=float("inf"))
        pairs.sort(key=pair_value)
        # Watched flights: latest airline-direct check + price history, and whether today's search still lists them.
        checks = checks_for(s, t) + (checks_for(s, t, True) if any(not w.ret_flights for w in t.watch) else [])
        watched, unsaved = [], services.watched_pairs(s, t, paths, [e.offer for e in in_search.values()], date.today())
        for w in t.watch:
            mine = [c for c in checks if matches_watch(c["offer"], w)]
            listed = services.one_way_offers(s, run["id"], w.out_date) if not w.ret_flights else [
                CashOffer.model_validate_json(r["offer"]) for r in s.db.execute(
                    "SELECT offer FROM offers WHERE run_id = ? AND depart = ? AND ret = ?",
                    (run["id"], w.out_date.isoformat(), (w.ret_date or w.out_date).isoformat()))]
            hits = [o for o in listed if matches_watch(o, w)] or [e.offer for e in unsaved if matches_watch(e.offer, w)]
            latest = mine[-1] if mine else None
            keys = ("verified_price", "sellers", "fares", "status")
            watched.append({**w.model_dump(mode="json"), "flights": " / ".join(" ".join(x) for x in (w.out_flights, w.ret_flights) if x),
                            "in_latest_search": bool(hits), "key": hits[0].key if hits else None,
                            "search_price": min((o.price for o in hits), default=None),
                            "latest_check": {**{k: latest[k] for k in keys}, "checked_at": latest["priced_at"]} if latest else None,
                            "history": [{"at": c["priced_at"], "price": c["verified_price"]}
                                        for c in mine if c["verified_price"] is not None]})
        one_way_checks = oneway_checks(s, name, since)

        def one_way_results(table, dates, leg):
            results = []
            for row in s.db.execute(f"SELECT * FROM {table} WHERE run_id = ? ORDER BY depart", (run["id"],)):
                if datetime.fromisoformat(row["depart"]).date() not in dates:
                    continue
                offers = []
                for raw in json.loads(row["offers"]):
                    offer = CashOffer.model_validate(raw)
                    if leave and table == "outbound_results" and offer.itineraries[0].origin != leave:
                        continue
                    ev = evaluate_offer(offer, [leg], t.prefs, rules)
                    if any("carry-on" not in reason for reason in ev.reasons):
                        continue
                    check = one_way_checks.get(offer.key)
                    check = check and check | {"outdated": check["price"] is not None and check["price"] < offer.price}
                    # The lowest price known to fit: the search's own, or a fare with a carry-on that the airline confirmed.
                    confirmed = check and not check["outdated"] and check["carry_on"] != CarryOn.EXCLUDED
                    fit_price = offer.price if ev.passes else check["price"] if confirmed else None
                    # Only an airline check can say that a one-way includes a carry-on. That the lowest fare has none is known.
                    offers.append({**offer_json(offer),
                                   "carry_on": ev.carry_on if ev.carry_on == CarryOn.EXCLUDED else CarryOn.UNKNOWN,
                                   "fit_price": fit_price, "check": check})
                results.append({"depart": row["depart"], "status": row["status"], "error": row["error"],
                                "options": sorted(offers, key=lambda o: (o["fit_price"] is None, o["fit_price"] or o["price"]))[:10]})
            return results

        outbound_only = one_way_results("outbound_results", t.outbound_dates, t.outbound)
        inbound_only = one_way_results("inbound_results", t.inbound_dates, t.return_)
        return {"run": dict(run), "pairs": pairs, "outbound_only": outbound_only, "inbound_only": inbound_only,
                "verifications": vers, "searches": searches,
                # Rules loosened since the search: it left out flights that may fit now (asked.py).
                "needs_search": needs_search(t, [json.loads(r["query"]) for r in s.db.execute(
                    "SELECT query FROM searches WHERE run_id = ? AND status != 'source_error'", (run["id"],))]),
                # Round trips over 31 nights that only the free search priced (search.PARTLY).
                "partly_priced": partly_priced(s, run["id"]),
                "price_to_beat": beat_json(s, t), "watched": watched,
                "reference": [r.model_dump() for r in t.reference_observations], "target_price": t.target_price,
                "estimates": services.other_estimates(s, t, date.today()), "from": place(t.origin), "to": place(t.destination)}

    @app.get("/api/trips/{name}/one-way-prices")
    def one_way_prices(paths: Mine, name: str, depart: date):
        """What each one-way flight of that day cost in every search, as {flight: prices}."""
        s = services.open_store(paths)
        t = trip_or_404(paths, s, name)
        run = max(s.runs_for(t), default=None)
        offers = {o.key: o for o in services.one_way_offers(s, run, depart)} if run and not t.tour else {}
        return tour.price_histories(s, t, list(offers.values())) if offers else {}

    @app.get("/api/trips/{name}/flights")
    def flights(paths: Mine, name: str, depart: date, ret: date, leave: str | None = None, out: str | None = None, back: str | None = None):
        """Departing and return flights for one choice of dates, and what the picked two cost now and in each search."""
        s = services.open_store(paths)
        t = trip_or_404(paths, s, name)
        cal = services.work_calendar(s)
        f = Flights(s, t, services.rules(paths), cal, depart, ret, leave if leave in t.origins else None)
        going, coming, out, back = f.lists(out, back)

        def row(r: dict) -> dict:
            return {**r, "flight": itinerary_json(r["flight"])}
        picked = None
        if out and back:
            since = (datetime.now() - services.CHECK_WINDOW).isoformat(timespec="seconds")
            checks = latest_checks(s, t, f.now.id, since, f"{out} || {back}")
            offers = []
            for e in (f.evaluate(o, cal) for o in f.tickets(out, back)):
                check = checks.get(e.offer.ticketing)
                # As in the results: an airline price below today's lowest fare was asked before a rise.
                offers.append(evaluation_json(e) | {"check": check and check | {
                    "outdated": check["price"] is not None and check["price"] < e.offer.price}})
            picked = {"out": out, "back": back, "flights": [itinerary_json(f.its[k]) for k in (out, back)],
                      "stay_hours": round(hours_there(f.its[out], f.its[back]), 1),
                      "offers": offers, "history": f.history(out, back)}
        return {"run": f.now and f.now.id, "out": [row(r) for r in going], "back": [row(r) for r in coming], "picked": picked,
                # Searches saved before every one-way price was kept can't price every pair.
                "all_priced": bool(f.now and f.now.legs), "earlier": f.earlier_bests()}

    @app.get("/api/trips/{name}/tour")
    def tour_view(paths: Mine, name: str, plan: str | None = None, pick: Annotated[list[str] | None, Query()] = None):
        """A trip with several stops: its cheapest plans, and the flights of one of them. `pick`: flights chosen by hand."""
        s = services.open_store(paths)
        t = trip_or_404(paths, s, name)
        if not t.tour:
            raise HTTPException(404, "this trip has one stop")
        prices = services.tour_prices(s, t, paths, recent=1)
        ranked, now = prices.ranked(prices.now), prices.now
        top, known = tour.shortlist(ranked), prices.options(now) if now else {}
        first = next((c for c in ranked if c.plan.id == plan), ranked[0])
        w = services.watched_plan(s, t, paths, date.today(), prices)
        chosen = prices.choose(now, first.plan, set(pick)) if pick else first

        def stops(c: tour.Chosen) -> list[dict]:
            on_the_way = [False] * (len(c.plan.order) - 1) + [c.plan.through]
            return [{"place": place(t.tour.places[i].place), "nights": n, "asked": least, "through": thru}
                    for i, n, least, thru in zip(c.plan.order, c.stays, tour.least_nights(t, c.plan.order), on_the_way, strict=True)]

        def option(f: tour.Flight) -> dict:
            return {**offer_json(f.offer), "price": f.price, "search_price": f.offer.price, "fits": f.fits,
                    "carry_on": f.evaluation.carry_on, "reasons": [] if f.fits else f.evaluation.reasons, "check": f.check}

        def ends(c: tour.Chosen) -> dict:
            return {"leave": c.plan.leave.isoformat(), "back": c.plan.back.isoformat()}

        def watch() -> dict:
            """`first`: the first total the airlines confirmed since it is watched. `plan` and `picks` show it on the page."""
            its = sorted((it for x in w.tickets for it in x.offer.itineraries), key=lambda it: it.depart)
            before = services.watched_before(s, t, w.chosen, w.since) if w.confirmed else []
            return {"since": w.since, "price": w.price, "confirmed": w.confirmed, "first": before[0] if before else None, "left": w.left,
                    "conflict": bool(w.chosen and w.chosen.conflict), "checks": sum(2 * len(x.offer.itineraries) for x in w.tickets),
                    "plan": w.plan and w.plan.id, "picks": w.picks,
                    "stops": stops(w.chosen) if w.chosen else [],
                    "leave": its[0].depart.date().isoformat(), "back": its[-1].depart.date().isoformat(),
                    "tickets": [{"from": x.offer.itineraries[0].origin, "to": x.offer.itineraries[0].destination, "state": x.state,
                                 "day": x.offer.itineraries[0].depart.date().isoformat()} for x in w.tickets]}

        def checks(tickets: list[tour.Flight]) -> int:
            return sum({f.offer.key: 2 * len(f.offer.itineraries) for f in tickets}.values())

        followed = w.chosen.tickets if w and w.price is not None and not w.left else []
        legs, both = prices.legs(chosen.plan)
        rounds = known.get(both, []) if both else []
        at = [place(t.origin), *(place(t.tour.places[i].place) for i in chosen.plan.order), place(t.origin)]
        cost = tour.price_histories(s, t, [f.offer for f in chosen.flights if f])
        flights = []
        for n, ((day, hop, later), f, (a, b)) in enumerate(zip(legs, chosen.flights, pairwise(at), strict=True)):
            every = known.get(hop, []) if hop else []
            if n in (0, len(legs) - 1):
                every = sorted(every + rounds, key=lambda x: x.price)
            shown = [x for x in every if x.fits] + [x for x in every if not x.fits][:5]
            flights.append({"day": day.isoformat(), "from": a, "to": b, "lands": (day + timedelta(days=later)).isoformat(),
                            "state": "own" if not hop else now.state(hop, every) if now else "new", "side": int(n == len(legs) - 1),
                            "picked": f and f.offer.key, "price": f and f.price, "options": [option(x) for x in shown],
                            "history": cost[f.offer.key] if f else []})
        priced = [c.price for c in tour.full(ranked)]
        short = sum(c.price is not None for c in ranked) - len(priced)  # priced, but left out for cutting a stay short
        ahead = ranked[0].plan.leave >= date.today()
        return {"run": now and {"id": now.id, "started_at": now.at},
                "confirmable": ahead and (ranked[0].price is not None or bool(services.tour_evaluations(s, t, paths))),
                "run_checks": None if ranked[0].price is None else checks(ranked[0].tickets + followed),
                "watch": w and watch(), "searches": prices.counts(), "n_plans": len(ranked), "n_priced": len(priced), "n_short": short,
                "highest": max(priced, default=None),
                "plans": [{"id": c.plan.id, "price": c.price, "stops": stops(c), **ends(c)} for c in top],
                "chosen": {"id": chosen.plan.id, "watched": bool(w and w.chosen) and {f.offer.key for f in chosen.tickets} == {
                               f.offer.key for f in w.chosen.tickets}, "price": chosen.price, "conflict": chosen.conflict, **ends(chosen),
                           "saves_through": tour.saved_through(ranked, chosen), "stays": stops(chosen), "flights": flights}}

    def picked_or_409(paths: services.Paths, s, trip: TripConfig, want: PlanIn | FlightsIn) -> tour.Chosen | Evaluation:
        find = services.picked_plan if isinstance(want, PlanIn) else services.picked_flights
        if found := find(s, trip, paths, want.picked(), date.today()):
            return found
        raise HTTPException(409, "These flights aren’t in the latest search any more. Reload the page to see what it found.")

    @app.put("/api/trips/{name}/tour/watch")
    def watch_plan(paths: Mine, name: str, want: PlanIn):
        s = services.open_store(paths)
        trip = trip_or_404(paths, s, name)
        services.watch_plan(s, trip, paths, picked_or_409(paths, s, trip, want), datetime.now())
        return {"ok": True}

    @app.delete("/api/trips/{name}/tour/watch")
    def stop_watching(paths: Mine, name: str):
        s = services.open_store(paths)
        trip_or_404(paths, s, name)
        s.watch_plan(name, datetime.now(), [])
        return {"ok": True}

    @app.get("/api/trips/{name}/history")
    def history(paths: Mine, name: str):
        s = services.open_store(paths)
        trip = trip_or_404(paths, s, name)
        runs = [{"id": r["id"], "started_at": r["at"], "best_price": r["price"], "best_verified": r["confirmed"],
                 "failed": bool(r["failed"]), "dates_failed": r["missed"] or 0}
                for r in (services.tour_prices(s, trip, paths, checked=False).history() if trip.tour
                          else run_prices(s.db, name, trip.monitor.recheck_after_days, s.runs_for(trip), trip.one_way))]
        return {"runs": runs, "pairs": s.best_price_history(name), "quotes": s.quotes(name)}

    @app.post("/api/trips/{name}/quotes")
    def add_quote(paths: Mine, name: str, q: QuoteIn):
        s = services.open_store(paths)
        trip_or_404(paths, s, name)
        s.add_quote(name, q.depart, q.ret, q.price, q.seller, q.note,
                    q.flights)
        return {"ok": True}

    @app.delete("/api/trips/{name}/quotes/{quote_id}")
    def delete_quote(paths: Mine, name: str, quote_id: int):
        s = services.open_store(paths)
        trip_or_404(paths, s, name)
        s.delete_quote(quote_id)
        return {"deleted": quote_id}

    # ---- jobs ----------------------------------------------------------------------------------
    @app.post("/api/trips/{name}/jobs")
    def start_job(paths: Mine, name: str, req: JobRequest):
        s = services.open_store(paths)
        trip = trip_or_404(paths, s, name)
        require_key(paths)
        if req.selection:
            if req.kind != "verify" or isinstance(req.selection, PlanIn) != bool(trip.tour):
                raise HTTPException(422, "Only confirming takes a selection: a plan for a trip with several stops, flights for any other.")
            picked_or_409(paths, s, trip, req.selection)
        if req.kind == "search" and not paths.person and home.on_server() and not home.QUEUE.online():
            raise HTTPException(409, "Free searches run on your home computer, which isn’t connected. Wake it up, then try again.")
        job_id = s.start_job(req.kind, name, "manual")
        submit(services.run_job, paths, req.kind, name, "manual", job_id=job_id,
               verify_top=req.verify_top, max_calls=req.max_calls, plan=req.selection and req.selection.picked())
        return s.job_run(job_id)

    @app.get("/api/trips/{name}/search-cost")
    def search_cost(paths: Mine, name: str):
        """What a search started now would use of a friend's paid searches, or the parts the owner pays for too. Null: free."""
        s = services.open_store(paths)
        trip = trip_or_404(paths, s, name)
        services.refresh_usage(s, paths)
        return services.run_cost(s, paths, trip)

    @app.get("/api/jobs")
    def jobs(paths: Mine, limit: int = 50, trip: str | None = None, alerts: bool = False):
        s = services.open_store(paths)
        trips = services.all_trips(s, paths)
        found = s.job_runs(limit=limit, trip=trip, alerted=alerts)
        routes = {n: s.run_routes(n) for n in {j["trip"] for j in found} if n}
        runs = [j | job_summary(s.db, j, trips.get(j["trip"]), routes.get(j["trip"], {})) for j in found]
        tours = {}
        for n in (n for n in routes if n in trips and trips[n].tour):
            # The runs listed here and some before them, for the price to compare with: not the whole history.
            oldest = min((j["run_id"] for j in found if j["trip"] == n and j["run_id"]), default=None)
            listed = sum(i >= oldest for i in s.runs_for(trips[n])) if oldest else 0
            tours[n] = services.tour_prices(s, trips[n], paths, checked=False, recent=listed + RECENT_RUNS)
        for j in runs:
            if (routes.get(j["trip"], {}).get(j["run_id"]) or ("", ""))[1] == TOUR_ROUTE:
                j |= tour_job(s.db, tours.get(j["trip"]), j)
        upcoming = scheduler.upcoming(paths) if scheduler else []
        for u in upcoming:
            at = datetime.fromisoformat(u["next_run"]).astimezone().replace(tzinfo=None) if u["next_run"] else datetime.now()
            u["trip_limit"] = trips[u["trip"]].monitor.max_calls_per_run if u["trip"] in trips else 0
            u["paid_limit"] = services.scheduled_limit(s, paths, trips[u["trip"]], at) if u["trip"] in trips else 0
        return {"runs": runs, "upcoming": upcoming}

    @app.get("/api/jobs/{job_id}")
    def job(paths: Mine, job_id: int):
        j = services.open_store(paths).job_run(job_id)
        if not j:
            raise HTTPException(404)
        return j

    # ---- home searches (home.py) ---------------------------------------------------------------
    @app.get("/api/home")
    def home_status(paths: Mine):
        if paths.person:  # friends' searches never run on the owner's computer
            return {"online": None, "last_seen": None}
        seen = home.QUEUE.last_seen
        online = home.QUEUE.online() or (False if home.on_server() else None)  # run locally, searches don't need it
        return {"online": online, "last_seen": seen.isoformat(timespec="seconds") if seen else None}

    @app.get("/api/home/next", dependencies=OWNER_ONLY)
    def home_next():
        return home.QUEUE.next()

    @app.post("/api/home/searches/{search_id}", dependencies=OWNER_ONLY)
    def home_answer(search_id: str, outcome: SearchOutcome):
        search = home.QUEUE.search(search_id)
        if search is None:
            raise HTTPException(409, "nobody is waiting for this search")
        if why := search.mismatch(outcome):
            raise HTTPException(422, why)
        if not home.QUEUE.answer(search_id, outcome):
            raise HTTPException(409, "nobody is waiting for this search")
        return {"ok": True}

    # ---- budget & settings ---------------------------------------------------------------------
    @app.get("/api/budget")
    def budget(paths: Mine):
        s = services.open_store(paths)
        services.refresh_usage(s, paths)
        b = services.current_budget(s, paths)
        return {**b.model_dump(), "settings": services.budget_settings(s).model_dump(),
                "daily": s.serp_daily_usage(b.month), "key_configured": bool(services.serpapi_key(paths))}

    @app.get("/api/budget/provider")
    def provider_budget(paths: Mine):
        """SerpApi's own count (free call) to reconcile with our ledger."""
        from flightlens.verify.serpapi import SerpApiError
        try:
            info = services.reconcile_provider_usage(services.open_store(paths), paths)
        except SerpApiError as e:
            raise HTTPException(502, str(e)) from None
        if info is None:
            raise HTTPException(400, "SERPAPI_API_KEY not set")
        return info

    @app.put("/api/settings/budget")
    def put_budget(paths: Mine, settings: BudgetSettings):
        services.open_store(paths).put_setting("budget", settings.model_dump())
        return settings

    # ---- UI ------------------------------------------------------------------------------------
    if UI_DIR.exists():
        app.mount("/_next", StaticFiles(directory=UI_DIR / "_next"), name="next-assets")

        # Each build renames its style and script files, so a page kept from before a deploy would load without them.
        fresh = {"Cache-Control": "no-cache"}

        @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
        def ui(path: str):
            if path.startswith("api/"):
                raise HTTPException(404)
            for candidate in (UI_DIR / path, UI_DIR / f"{path}.html", UI_DIR / path / "index.html"):
                if candidate.is_file() and UI_DIR in candidate.resolve().parents:
                    return FileResponse(candidate, headers=fresh)
            return FileResponse(UI_DIR / "index.html", headers=fresh)

    return app
