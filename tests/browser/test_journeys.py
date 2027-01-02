"""What a person does in the dashboard, in a real browser: the built `web/out`, served by `flightlens serve` with invented
data and no keys. Not part of `uv run pytest`. From the project folder, after `npm run build` in web/:

  uv run --group browser playwright install chromium --only-shell && uv run --group browser pytest tests/browser

Every test also fails if a page logs a console error, or asks for anything that isn't on the local server.
"""
import os
import re
import socket
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page, expect
from seed import ROOT, seed

DESKTOP, PHONE = {"width": 1280, "height": 900}, {"width": 390, "height": 844}
SOON = (date.today().replace(day=1) + timedelta(70)).replace(day=6)
WIDTHS = pytest.mark.parametrize("size", [DESKTOP, PHONE], ids=["desktop", "phone"])


@pytest.fixture(scope="session")
def server(tmp_path_factory):
    if not (ROOT / "web" / "out" / "index.html").exists():
        pytest.fail("The dashboard isn't built. Run `npm run build` in web/ first.")
    home = tmp_path_factory.mktemp("home")
    seed(home)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    # Only these settings, so no key from this computer gets in. The dead proxy stops the server itself from going online.
    env = {k: os.environ[k] for k in ("PATH", "HOME", "TZ") if k in os.environ} | {
        "FLIGHTLENS_HOME": str(home), "HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9"}
    log = home / "server.log"
    with log.open("w") as out:
        process = subprocess.Popen([Path(sys.executable).with_name("flightlens"), "serve", "--no-scheduler", "--port", str(port)],
                                   env=env, cwd=home, stdout=out, stderr=subprocess.STDOUT)
    url, deadline = f"http://127.0.0.1:{port}", time.monotonic() + 30
    try:
        while True:
            try:
                httpx.get(f"{url}/health", trust_env=False).raise_for_status()
                break
            except httpx.HTTPError:
                if process.poll() is not None or time.monotonic() > deadline:
                    pytest.fail(f"The server didn't start:\n{log.read_text()}")
                time.sleep(0.05)
        yield url
    finally:
        process.terminate()
        process.wait(10)


@pytest.fixture(scope="session")
def base_url(server):
    return server


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args):
    # A service worker's requests would get past the check in `page`.
    return browser_context_args | {"viewport": DESKTOP, "locale": "en-US", "service_workers": "block"}


@pytest.fixture
def page(page: Page, server):
    elsewhere, errors = [], []

    def local_only(route):
        if route.request.url.startswith(f"{server}/"):
            return route.continue_()
        elsewhere.append(route.request.url)
        route.abort()

    page.set_default_timeout(10_000)
    page.context.route("**/*", local_only)
    page.on("websocket", lambda ws: elsewhere.append(ws.url))
    page.on("console", lambda m: m.type == "error" and errors.append(f"{m.text} ({m.location.get('url')})"))
    page.on("pageerror", lambda e: errors.append(str(e)))
    yield page
    assert not elsewhere, "the page asked for something outside the local server"
    assert not errors, "the page logged errors"


def fits(page: Page) -> None:
    """Nothing makes the page scroll sideways."""
    wide = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
    assert wide <= 0, f"{page.url} is {wide}px wider than the screen"


def test_trip_page_opens_on_the_best_match(page):
    page.goto("/")
    expect(page.get_by_role("region", name="Selected trip")).to_contain_text("Boston to Denver")
    page.get_by_role("link", name="See dates").press("Enter")  # a mouse left over the board would pick the dates under it
    expect(page.get_by_role("heading", name="When should you go to Denver?")).to_be_visible()

    # The best weekend is the second of the three.
    summary = page.locator(".readout")
    expect(summary).to_contain_text("Fri, Jan 15 to Sun, Jan 17")
    expect(summary).to_contain_text("$265")
    expect(summary).to_contain_text("Your best match")
    expect(summary).to_contain_text("$35 under your $300 target")
    dates = page.get_by_role("group", name="Dates")
    expect(dates.get_by_role("button", pressed=True)).to_contain_text("$265")
    dates.get_by_role("button", name="Fri, Jan 8 to Sun, Jan 10").click()
    expect(summary).to_contain_text("$385")
    expect(summary).to_contain_text("Ranked 2 of 2")


@WIDTHS
def test_view_flights_shows_the_flights_of_the_chosen_dates(page, size):
    page.set_viewport_size(size)
    page.goto("/trip?name=denver-weekend")
    page.get_by_role("button", name="View flights").click()
    flights = page.get_by_role("region", name="Flights for Fri, Jan 15 to Sun, Jan 17")
    for text in ("DL101", "UA203", "$265"):
        expect(flights.get_by_text(text).first).to_be_visible()
    fits(page)

    page.get_by_role("group", name="Dates").get_by_role("button", name="Fri, Jan 8 to Sun, Jan 10").click()
    other = page.get_by_role("region", name="Flights for Fri, Jan 8 to Sun, Jan 10")
    expect(other.get_by_text("$385").first).to_be_visible()
    expect(flights).to_have_count(0)
    fits(page)


@WIDTHS
def test_the_form_saves_a_new_trip(page, size):
    page.set_viewport_size(size)
    name = f"new-trip-{size['width']}"
    page.goto("/")
    page.get_by_role("link", name="New trip").click()
    for side, city in (("From", "Boston"), ("To", "Denver")):
        page.get_by_role("combobox", name=side, exact=True).fill(city)
        page.get_by_role("option", name=city).first.click()
    page.get_by_label("Trip name").fill(name)
    page.get_by_label("Target price").fill("280")
    page.get_by_role("button", name="Use exact dates").click()
    page.get_by_label("Leave no earlier than").fill("2038-02-05")
    page.get_by_label("Leave no later than").fill("2038-02-12")
    page.get_by_role("button", name="Nonstop", exact=True).click()
    fits(page)
    page.get_by_role("button", name="Save trip").click()

    page.wait_for_url(f"**/trip?name={name}")
    expect(page.locator(".readout")).to_contain_text("Not searched yet")
    page.get_by_role("link", name="Edit trip").click()  # what was stored, not what was typed
    expect(page.get_by_role("heading", name=f"Edit {name}")).to_be_visible()
    expect(page.get_by_role("group", name="Airports, from").get_by_role("button", name="BOS")).to_be_visible()
    expect(page.get_by_role("group", name="Airports, to").get_by_role("button", name="DEN")).to_be_visible()
    expect(page.get_by_label("Target price")).to_have_value("280")
    expect(page.get_by_label("Leave no earlier than")).to_have_value("2038-02-05")
    expect(page.get_by_label("Leave no later than")).to_have_value("2038-02-12")
    expect(page.get_by_role("button", name="Nonstop", exact=True)).to_have_attribute("aria-pressed", "true")


def test_a_failed_search_is_never_no_flights(page):
    def never_none():
        text = page.locator("body").inner_text()
        assert not re.search(r"no flights|nothing fits|none fit", text, re.I), text

    # Every date failed, though the search a week ago found a price.
    page.goto("/")
    page.get_by_role("button", name="Chicago").click()
    lead = page.get_by_role("region", name="Selected trip")
    expect(lead).to_contain_text("Couldn’t check. Price unknown")
    expect(lead).to_contain_text("There may be flights")
    never_none()
    lead.get_by_role("link", name="Open trip").click()
    expect(page.get_by_role("heading", name="We couldn’t check these dates.")).to_be_visible()
    expect(page.get_by_text("so the price is unknown. There may be flights.")).to_be_visible()
    never_none()

    # One of three weekends failed.
    page.goto("/trip?name=denver-weekend")
    expect(page.get_by_text("Couldn’t check 1 of 3 date choices")).to_be_visible()
    page.get_by_role("button", name="Fri, Jan 22 to Sun, Jan 24, Couldn’t check, price unknown").click()
    expect(page.get_by_role("heading", name="We couldn’t check these dates.")).to_be_visible()
    never_none()


PAGES = {"/": "Boston to Denver", "/trip?name=denver-weekend": "When should you go to Denver?", "/edit": "New trip",
         "/edit?name=denver-weekend": "Edit denver-weekend", "/trip?name=west-coast": "Denver, Seattle, Los Angeles",
         "/edit?name=west-coast": "Edit west-coast", "/monitor": "Activity", "/settings": "Settings", "/setup": "Your SerpApi key",
         "/admin": "Admin"}


@WIDTHS
def test_every_page_loads(page, size):
    page.set_viewport_size(size)
    for path, title in PAGES.items():
        page.goto(path)
        expect(page.get_by_role("heading", name=title, level=1)).to_be_visible()
        expect(page.get_by_text(re.compile("^Loading"))).to_have_count(0)
        if path == "/":
            expect(page.locator(".stage canvas")).to_be_visible()  # the globe loads after everything else
        fits(page)


@WIDTHS
def test_the_globe_names_every_stop_of_a_trip(page, size):
    page.add_init_script("""window.drawn = []; const write = CanvasRenderingContext2D.prototype.fillText;
        CanvasRenderingContext2D.prototype.fillText = function (text, ...at) {
            window.drawn.push(text); return write.call(this, text, ...at); }""")
    page.set_viewport_size(size)
    page.goto("/")
    page.get_by_role("button", name="Denver, Seattle and Los Angeles").click()
    page.wait_for_function("['SEA', 'LAX'].every((stop) => window.drawn.includes(stop))")


def test_picking_another_departure_updates_the_trip(page):
    page.goto("/trip?name=denver-weekend")
    page.get_by_role("button", name="View flights").click()
    flights = page.get_by_role("region", name="Flights for Fri, Jan 15 to Sun, Jan 17")
    leaving = flights.get_by_role("region", name="Departing, Fri, Jan 15")
    returning = flights.get_by_role("region", name="Return, Sun, Jan 17")
    expect(flights.get_by_role("heading", name="Your best match, 55 hours in Denver")).to_be_visible()
    expect(leaving.get_by_role("button", pressed=True)).to_contain_text("7 AM to 10 AM")
    expect(returning.get_by_role("button")).to_contain_text(["$250", "$265"])

    leaving.get_by_role("button", name="12 PM to 3 PM").click()
    picked = flights.get_by_role("heading", name="The flights you picked, 50 hours in Denver")
    expect(picked).to_be_visible()
    expect(picked.locator("..")).to_contain_text("$295")
    expect(leaving.get_by_role("button", pressed=True)).to_contain_text("12 PM to 3 PM")
    expect(returning.get_by_role("button")).to_contain_text(["$280", "$295"])


def test_a_phone_shows_one_direction_at_a_time(page):
    page.set_viewport_size(PHONE)
    page.goto("/trip?name=denver-weekend")
    page.get_by_role("button", name="View flights").click()
    switch = page.get_by_role("group", name="Which flight to change")
    leaving, returning = page.get_by_role("region", name="Departing, Fri, Jan 15"), page.get_by_role("region", name="Return, Sun, Jan 17")
    expect(leaving).to_be_visible()
    expect(returning).to_be_hidden()
    fits(page)

    switch.get_by_role("button", name="Return, 5 PM").click()
    expect(returning).to_be_visible()
    expect(leaving).to_be_hidden()
    returning.get_by_role("button", name="10 AM to 4 PM").click()
    expect(switch.get_by_role("button", name="Return, 10 AM")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_role("heading", name="The flights you picked, 48 hours in Denver")).to_be_visible()
    fits(page)


@WIDTHS
def test_a_trip_with_several_stops(page, size):
    """The form turns into a list of stops and back, and the page shows the cheapest days."""
    page.set_viewport_size(size)
    name = f"stops-{size['width']}"
    page.goto("/edit")
    for side, city in (("From", "Boston"), ("To", "Denver")):
        page.get_by_role("combobox", name=side, exact=True).fill(city)
        page.get_by_role("option", name=city).first.click()
    page.get_by_role("button", name="Add a stop").click()
    page.get_by_role("combobox", name="Stop 2", exact=True).fill("Seattle")
    page.get_by_role("option", name="Seattle").first.click()
    pick_days(page, "Boston to Denver", SOON)
    pick_days(page, "Seattle to Boston", SOON + timedelta(4))
    page.get_by_label("Trip name").fill(name)
    expect(page.get_by_text("You asked for 6 nights, but these dates leave room for 4.")).to_be_visible()
    save = page.get_by_role("button", name="Save trip")
    expect(save).to_be_disabled()
    pick_days(page, "Seattle to Boston", SOON + timedelta(8))
    expect(page.get_by_text("5 free searches, comparing 3 plans.")).to_be_visible()
    expect(page.get_by_text("2 nights can go wherever the flights are cheapest")).to_be_visible()
    fits(page)
    save.click()
    page.wait_for_url(f"**/trip?name={name}")
    expect(page.get_by_role("heading", name="Denver, Seattle", level=1)).to_be_visible()
    expect(page.get_by_text("Not searched yet", exact=True)).to_be_visible()
    fits(page)

    page.goto("/edit?name=west-coast")
    for stop in ("Los Angeles", "Seattle"):
        page.get_by_role("button", name=f"Remove {stop}").click()
    expect(page.get_by_role("combobox", name="To", exact=True)).to_have_value("DEN")
    expect(page.get_by_role("combobox", name="From", exact=True)).to_have_value("BOS")


def pick_days(page, route: str, *days: date) -> None:
    """One day for a flight, or the two ends of a range, from its calendar."""
    page.get_by_role("button", name=f"Day to fly from {route}").click()
    calendar = page.get_by_role("dialog", name=f"Days to fly from {route}")
    for d in days:
        while not calendar.get_by_text(f"{d:%B %Y}", exact=True).is_visible():
            calendar.get_by_role("button", name="Month after").click()
        calendar.get_by_role("button", name=re.compile(rf"^{d:%a, %b} {d.day}\b")).click()
    calendar.get_by_role("button", name="Done").click()
    expect(calendar).to_be_hidden()


@WIDTHS
def test_each_flight_of_several_stops_has_an_exact_day_a_range_or_any_day(page, size):
    page.set_viewport_size(size)
    saved = []
    page.goto("/edit?name=west-coast")
    form, save = page.locator(".form"), page.get_by_role("button", name="Save trip")
    there, middle, onward, home = (page.get_by_role("button", name=f"Day to fly from {r}") for r in (
        "Boston to Denver", "Denver to Seattle", "Seattle to Los Angeles", "Los Angeles to Boston"))
    expect(there).to_have_text("Sat, Mar 6")
    expect(middle).to_have_text("Any day that fits")
    order, nights = page.get_by_role("checkbox", name=re.compile("in any order")), page.get_by_role("group", name="Nights in Denver")
    order.check()

    middle.click()  # the keyboard: into the calendar, four days on, and out again
    calendar = page.get_by_role("dialog")
    expect(calendar.get_by_role("button", name=re.compile("^Sat, Mar 6, another flight"))).to_be_focused()
    fits(page)
    for key in ("ArrowDown", "ArrowLeft", "ArrowLeft", "ArrowLeft", "Enter"):
        page.keyboard.press(key)
    expect(calendar).to_contain_text("Exactly Mar 10")
    expect(middle).to_have_text("Wed, Mar 10")
    page.keyboard.press("Escape")
    expect(calendar).to_be_hidden()
    expect(middle).to_be_focused()
    expect(nights).to_contain_text("4 nights from your dates")
    expect(order).to_be_disabled()
    expect(order).not_to_be_checked()
    expect(form).to_contain_text("Off while Denver to Seattle has its own day")
    expect(save).to_be_enabled()

    pick_days(page, "Denver to Seattle", date(2038, 3, 12))
    expect(page.get_by_role("alert").filter(has_text="night")).to_contain_text("leave 1 night in Los Angeles, and you asked for at least 3")
    expect(save).to_be_disabled()

    pick_days(page, "Denver to Seattle", date(2038, 3, 8), date(2038, 3, 10))
    expect(middle).to_have_text("Mon, Mar 8 to Wed, Mar 10")
    expect(form).to_contain_text("3 to 4 nights in Denver, 3 to 4 nights in Seattle and 3 to 4 nights in Los Angeles.")
    expect(form).to_contain_text("Mon, Mar 8 doesn’t fit, so it isn’t searched.")
    pick_days(page, "Seattle to Los Angeles", date(2038, 3, 13))
    expect(save).to_be_enabled()
    fits(page)
    middle.click()
    calendar.get_by_role("button", name="Any day", exact=True).click()
    page.get_by_role("heading", name="The days you leave and fly home").click()  # anywhere else closes it
    expect(calendar).to_be_hidden()
    expect(middle).to_have_text("Any day that fits")

    flex = page.get_by_role("group", name="The days you leave and fly home")
    flex.get_by_role("button", name="1 day either side").click()
    expect(there).to_have_text("Fri, Mar 5 to Sun, Mar 7")
    pick_days(page, "Los Angeles to Boston", date(2038, 3, 16))
    expect(flex.get_by_role("button", pressed=True)).to_have_count(0)
    expect(there).to_have_text("Fri, Mar 5 to Sun, Mar 7")
    page.route("**/api/trips/west-coast", lambda r: (saved.append(r.request.post_data_json), r.fulfill(json={}))
               if r.request.method == "PUT" else r.continue_())
    save.click()
    page.wait_for_url("**/trip?name=west-coast")
    tour = saved[0]["tour"]
    assert (tour["leave"], tour["leave_until"], tour["back"], tour["back_until"], tour["flex_days"]) == (
        "2038-03-05", "2038-03-07", "2038-03-16", None, 0)
    assert [p.get("day") for p in tour["places"]] == [None, None, "2038-03-13"] and not tour["any_order"]


@WIDTHS
def test_the_cheapest_days_and_another_flight(page, size):
    page.set_viewport_size(size)
    page.goto("/trip?name=west-coast")
    plans = page.get_by_role("group", name="Ways to spend your nights")
    expect(plans.get_by_role("button", pressed=True)).to_contain_text("Denver 4, Seattle 3, Los Angeles 3")
    expect(plans.get_by_role("button", pressed=True)).to_contain_text("$500")
    flights = page.get_by_role("region", name="Your flights")
    expect(flights).to_contain_text("4 nights in Denver, Sat, Mar 6 to Wed, Mar 10")
    fits(page)
    expect(flights).to_contain_text("AS301")
    flights.get_by_role("button", name="Change flight, Denver to Seattle. 1 other flight, price history").click()
    expect(flights.get_by_role("img", name=re.compile(r"^Price of this flight by search, from \$70 .* to \$50"))).to_be_visible()
    fits(page)
    flights.get_by_role("button", name="3 PM to 5 PM").click()
    expect(flights.get_by_role("img", name=re.compile(r"^Price of this flight by search, from \$90 .* to \$70"))).to_be_visible()
    expect(page.get_by_text("You changed a flight.")).to_be_visible()
    expect(page.locator(".price")).to_contain_text("$520")
    fits(page)
    plans.get_by_role("button", name="Denver 3, Seattle 4, Los Angeles 3").click()
    expect(page.locator(".price")).to_contain_text("$540")


def test_a_flight_sold_in_several_round_trips_counts_once(page):
    def with_round_trips(route):
        answer = route.fetch()
        data = answer.json()
        first, last = data["chosen"]["flights"][0], data["chosen"]["flights"][-1]
        there = first["options"][-1]
        first["options"] += [there | {"key": f"round-{n}", "itineraries": [there["itineraries"][0], home | {"flights": [f"AS{n}"]}]}
                             for n, home in enumerate([last["options"][0]["itineraries"][0]] * 5)]
        route.fulfill(response=answer, json=data)
    page.route("**/api/trips/west-coast/tour?*", with_round_trips)
    page.goto("/trip?name=west-coast")
    expect(page.get_by_role("button", name="Change flight, Boston to Denver. 1 other flight, price history")).to_be_visible()


@WIDTHS
def test_a_plan_that_does_not_load_says_so(page, size):
    page.set_viewport_size(size)
    page.goto("/trip?name=west-coast")
    plans = page.get_by_role("group", name="Ways to spend your nights")
    expect(plans.get_by_role("button", pressed=True)).to_contain_text("Denver 4")
    page.route("**/api/trips/west-coast/tour?*", lambda route: route.fulfill(content_type="application/json", body="not an answer"))
    plans.get_by_role("button", name="Denver 3, Seattle 4, Los Angeles 3").click()
    warning = page.get_by_role("alert").filter(has_text="may be out of date")
    expect(warning).to_be_visible()
    fits(page)
    page.unroute("**/api/trips/west-coast/tour?*")
    warning.get_by_role("button", name="Try again").click()
    expect(warning).to_be_hidden()
    expect(page.locator(".price")).to_contain_text("$540")


@WIDTHS
def test_adding_stops_to_a_saved_trip_says_what_is_lost_and_when_they_cannot_be_checked(page, size):
    page.set_viewport_size(size)
    page.goto("/edit?name=denver-weekend")
    lost = page.get_by_text("Saving replaces this trip’s dates")
    page.get_by_role("button", name="Add a stop").wait_for()
    expect(lost).to_be_hidden()
    page.get_by_role("button", name="Add a stop").click()
    expect(lost).to_be_visible()
    page.route("**/api/tour-plan", lambda route: route.fulfill(content_type="application/json", body="not an answer"))
    page.get_by_role("combobox", name="Stop 2", exact=True).fill("Seattle")
    page.get_by_role("option", name="Seattle").first.click()
    pick_days(page, "Boston to Denver", SOON)
    pick_days(page, "Seattle to Boston", SOON + timedelta(8))
    failed = page.get_by_role("alert").filter(has_text="Couldn’t check these stops")
    expect(failed).to_be_visible()
    fits(page)
    page.unroute("**/api/tour-plan")
    failed.get_by_role("button", name="Try again").click()
    expect(failed).to_be_hidden()
    expect(page.get_by_role("button", name="Save trip")).to_be_enabled()

    page.goto("/edit?name=west-coast")
    page.get_by_role("button", name="Remove Seattle").wait_for()
    expect(lost).to_be_hidden()


@WIDTHS
def test_a_total_with_a_failed_search_is_unknown_not_nothing_fits(page, size):
    page.set_viewport_size(size)
    page.goto("/monitor")
    line = page.get_by_text("Couldn’t get a total for Miami")
    expect(line).to_be_visible()
    expect(page.get_by_text("Nothing for Miami fits your rules")).to_be_hidden()
    fits(page)


@WIDTHS
def test_the_same_home_airport_can_be_asked_for_with_several_stops(page, size):
    page.set_viewport_size(size)
    page.goto("/edit?name=west-coast")
    rule = page.get_by_label("Fly home to the airport I left from")
    page.get_by_role("button", name="Remove Seattle").wait_for()
    expect(rule).to_be_hidden()  # Boston has one airport
    page.get_by_role("combobox", name="From", exact=True).fill("New York")
    page.get_by_role("option", name="New York").first.click()
    expect(rule).to_be_visible()
    fits(page)


@WIDTHS
def test_a_friend_is_offered_emails_and_can_say_yes_or_no(page, size):
    page.set_viewport_size(size)
    said = []
    me = {"email": "ana@example.com", "role": "friend", "needs_key": False, "has_trips": True, "email_alerts": False, "offer_email": True}
    page.route("**/api/me", lambda r: r.fulfill(json=me))
    page.route("**/api/alerts/email", lambda r: (said.append(r.request.post_data_json), r.fulfill(json={})))
    page.goto("/")
    offer = page.get_by_role("region", name="Email alerts")
    expect(offer).to_contain_text("ana@example.com")
    fits(page)
    offer.get_by_role("button", name="Email me").click()
    expect(offer).to_contain_text("Email alerts are on")
    page.reload()
    offer.get_by_role("button", name="Not now").click()
    expect(offer).to_have_count(0)
    assert said == [{"on": True}, {"on": False}]


@WIDTHS
def test_the_chat_fills_in_several_stops_and_undo_takes_them_out(page, size):
    page.set_viewport_size(size)
    stop = {"nights": 3, "by": "fly", "overnight": False}
    both = [{"place": "DEN", **stop}, {"place": "SEA", **stop}]
    answers = [
        {"reply": "Denver, then Seattle.", "changes": {"name": "west", "origin": "BOS", "tour": {
            "leave": "2038-03-06", "back": "2038-03-14", "flex_days": 0, "any_order": False, "home_by": "fly", "places": both}}},
        {"reply": "A day either way.", "changes": {
            "tour.flex_days": 1, "tour.there.depart_between": {"start": "17:00:00", "end": None},
            "tour.places": [both[0], {**both[1], "nights": 4}]}},
        {"reply": "Just Denver.", "changes": {"tour": None, "destination": "DEN"}}]
    asked = []

    def answer(r):
        if r.request.method == "GET":
            return r.fulfill(json={"available": True, "left_percent": None})
        asked.append(r.request.post_data_json["messages"])
        r.fulfill(json={"left_percent": None, "rejected": [], "suggestions": [], **answers.pop(0)})
    page.route("**/api/trip-assistant", answer)
    chat, form = page.get_by_role("complementary", name="Trip assistant"), page.locator(".form")

    def say(text: str) -> None:
        if not chat.is_visible():
            page.get_by_role("button", name="Fill in with AI").click()
        chat.get_by_role("textbox", name="Message").fill(text)
        page.keyboard.press("Enter")  # clicking Send would make Playwright scroll the page

    page.goto("/edit")
    page.get_by_role("button", name="Fill in with AI").click()
    chat.get_by_role("button", name="Close").click()
    expect(chat).to_be_hidden()
    expect(page.get_by_role("button", name="Fill in with AI")).to_be_focused()
    say("Denver, then Seattle")
    expect(chat).to_contain_text("one stay → DEN 3 nights, SEA 3 nights")
    if size == DESKTOP:
        expect(form.get_by_role("group", name="Nights in Denver")).to_be_in_viewport()
    expect(form.get_by_role("group", name="Nights in Seattle")).to_contain_text("3 nights")
    say("A day either way, and a night more in Seattle")
    expect(chat).to_contain_text("A day either way.")
    expect(form.get_by_role("group", name="Nights in Seattle")).to_contain_text("4 nights")
    expect(form.get_by_text("Updated, was exactly these")).to_have_count(1)
    expect(chat).to_contain_text("any time → 5 PM or later")
    expect(form.get_by_text("Leaves 5 PM or later")).to_have_count(1)
    fits(page)
    say("Only Denver")
    expect(form.get_by_role("button", name="Add a stop")).to_have_count(1)
    # What each answer replaced goes along, so "put it back" can be answered.
    assert asked[2][1]["replaced"]["tour"] is None and asked[2][3]["replaced"]["tour.places"][1]["nights"] == 3
    chat.get_by_role("button", name=re.compile("^Undo")).last.click()
    expect(form.get_by_role("group", name="Nights in Seattle")).to_contain_text("4 nights")
    fits(page)


@WIDTHS
def test_flight_times_of_a_trip_with_several_stops(page, size):
    """A limit on the flights between stops picks other flights at once, without a new search."""
    page.set_viewport_size(size)

    def set_between(part: str) -> None:
        page.goto("/edit?name=west-coast")
        page.get_by_role("group", name="Flights between stops: part of the day").get_by_role("button", name=part).click()
        fits(page)
        page.get_by_role("button", name="Save trip").click()
        page.wait_for_url("**/trip?name=west-coast")
    set_between("Afternoon")
    flights = page.get_by_role("region", name="Your flights")
    expect(flights).to_contain_text("UA303")
    expect(flights).to_contain_text("DL307")
    expect(page.locator(".price")).to_contain_text("$535")
    set_between("Any time")
    expect(page.locator(".price")).to_contain_text("$500")


def change(page: Page, url: str, edit) -> None:
    """Edits the server's answer to `url`."""
    def answer(route):
        response = route.fetch()
        body = response.json()
        edit(body)
        route.fulfill(response=response, json=body)
    page.route(url, answer)


@pytest.mark.parametrize("width", [320, 390])
def test_long_values_fit_a_phone(page, width):
    page.set_viewport_size({"width": width, "height": 844})
    name = "aleksandra_and_tomeks_10th_anniversary_with_both_families"

    def longer(body):
        for it in body["picked"]["flights"]:
            it |= {"stops": 3, "via": ["ORD", "SEA", "LAX"], "duration_min": 2525, "carriers": ["EY", "6E"],
                   "arrive": it["arrive"].replace("-15T", "-17T").replace("-17T2", "-18T2")}
    change(page, "**/api/trips/denver-weekend", lambda t: t.update(origin="BOS,JFK"))
    change(page, "**/denver-weekend/flights?*", longer)
    change(page, "**/denver-weekend/results", lambda r: r["airport_names"].update(
        BOS="Logan, Boston", DEN="Trivandrum, Thiruvananthapuram"))
    change(page, "**/denver-weekend/history", lambda h: (h["runs"][0].update(started_at="2020-11-01T12:00:00Z"), h.update(quotes=[{
        "id": 1, "depart": "2038-01-15", "ret": "2038-01-17", "price": 11020, "seller": name, "flights": None,
        "created_at": "2038-01-01T12:00:00Z",
        "note": "https://example.com/quotes/9f8e7d6c5b4a4c3d8e2f1a0b9c8d7e6f9f8e7d6c5b4a4c3d8e2f"}])))
    page.goto("/trip?name=denver-weekend")
    expect(page.get_by_text("Nov 1, 2020").first).to_be_visible()  # another year is named
    page.get_by_text("Prices you saw yourself").click()
    price, seller = page.locator(".offer-row .num").first, page.locator(".offer-row p").first
    expect(price).to_have_text("$11,020")
    assert price.evaluate("e => { const r = document.createRange(); r.selectNodeContents(e); return r.getBoundingClientRect().right }") \
        < seller.bounding_box()["x"]
    fits(page)
    page.get_by_role("button", name="View flights").click()
    leg = page.locator(".leg").first
    expect(leg).to_contain_text("Etihad, IndiGo")
    expect(leg.get_by_text("3 stops, ORD, SEA, LAX")).to_be_visible()
    length, line = leg.locator(".phone").bounding_box(), leg.locator(".stops-text").bounding_box()
    assert line["y"] - 2 <= length["y"] <= line["y"] + line["height"], "the length of the flight isn't in the line with its stops"
    # No two pieces of text in the leg cover each other.
    assert leg.evaluate("""leg => {
        const boxes = [], walk = document.createTreeWalker(leg, NodeFilter.SHOW_TEXT);
        while (walk.nextNode()) {
            const r = document.createRange();
            r.selectNodeContents(walk.currentNode);
            for (const b of r.getClientRects()) if (b.width > 1) boxes.push([walk.currentNode.data, b]);
        }
        return boxes.flatMap(([a, x], i) => boxes.slice(i + 1).filter(([, y]) =>
            Math.min(x.right, y.right) - Math.max(x.left, y.left) > 1
            && Math.min(x.bottom, y.bottom) - Math.max(x.top, y.top) > 6).map(([b]) => [a, b]));
    }""") == []
    fits(page)

    page.unroute("**/api/trips/denver-weekend")
    change(page, "**/api/trips/denver-weekend", lambda t: t.update(name=name))
    page.reload()
    expect(page.get_by_text(name).first).to_be_visible()
    fits(page)


def test_dates_without_flights_never_say_that_none_fit(page):
    def empty(body):
        for p in body["pairs"]:
            p |= {"status": "no_results", "errors": [], "options": [], "needs_fare": [], "rejected": [], "pick": None, "ruled_out": None}
    change(page, "**/denver-weekend/results", empty)
    page.goto("/trip?name=denver-weekend")
    expect(page.get_by_role("heading", name="No flights listed for these dates.")).to_be_visible()
    dates = page.get_by_role("group", name="Dates")
    expect(dates.get_by_text("None listed")).to_have_count(3)
    expect(dates).not_to_contain_text("Nothing fits")


@WIDTHS
def test_dates_are_in_order_on_a_phone_and_in_rows_on_a_desktop(page, size):
    """The labels of the rows ("Back Monday") only show on a wide screen, so without them the dates must run in order."""
    page.set_viewport_size(size)
    change(page, "**/denver-weekend/results", lambda r: r["pairs"].extend(
        [p | {"ret": p["ret"][:-2] + str(int(p["ret"][-2:]) + 1)} for p in r["pairs"]]))
    page.goto("/trip?name=denver-weekend")
    cells = page.get_by_role("group", name="Dates").get_by_role("button")
    expect(cells).to_have_count(6)
    seen = cells.evaluate_all("""all => all.map(e => [e.getBoundingClientRect(), e.dataset.key])
        .sort(([a], [b]) => a.top - b.top || a.left - b.left).map(([, key]) => key)""")
    days = ["2038-01-08|2038-01-10", "2038-01-15|2038-01-17", "2038-01-22|2038-01-24"]
    later = ["2038-01-08|2038-01-11", "2038-01-15|2038-01-18", "2038-01-22|2038-01-25"]
    assert seen == (days + later if size == DESKTOP else sorted(days + later))


def covered(page: Page, selector: str) -> list:
    """Pieces of text inside each of these elements that cover each other, or stick out of it."""
    return page.locator(selector).evaluate_all("""all => all.flatMap(e => {
        const boxes = [], box = e.getBoundingClientRect(), walk = document.createTreeWalker(e, NodeFilter.SHOW_TEXT);
        while (walk.nextNode()) {
            const r = document.createRange();
            if (walk.currentNode.parentElement.closest('.sr-only')) continue;
            r.selectNodeContents(walk.currentNode);
            for (const b of r.getClientRects()) if (b.width > 1) boxes.push([walk.currentNode.data, b]);
        }
        return boxes.filter(([, b]) => b.right > box.right + 1).map(([a]) => a).concat(boxes.flatMap(([a, x], i) => boxes.slice(i + 1)
            .filter(([, y]) => Math.min(x.right, y.right) - Math.max(x.left, y.left) > 1
                && Math.min(x.bottom, y.bottom) - Math.max(x.top, y.top) > 6)
            .map(([b]) => `${a} / ${b}`)));
    })""")


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_long_trip_names_fit_the_overview_and_activity(page, width):
    page.set_viewport_size({"width": width, "height": 844})
    name = "aleksandra_and_tomeks_10th_anniversary_with_both_families_2038"

    def longer(trips):
        next(t for t in trips if t["trip"]["name"] == "denver-weekend")["trip"]["name"] = name

    def run(body):
        body["runs"] = [r | {"trip": name, "alerts": [f"↓ {name}: watched flights dropped $300"]} for r in body["runs"]]
        body["upcoming"] = [{"id": f"{i}", "trip": name if i < 1 else f"trip-{i}", "next_run": f"2038-01-{i + 1:02}T07:00:00Z",
                             "waiting_until": None, "paid_limit": 0, "trip_limit": 0} for i in range(9)]
    change(page, "**/api/trips", longer)
    change(page, "**/api/jobs?*", run)
    page.goto("/")
    expect(page.locator(".trip-row", has_text=name)).to_be_visible()
    fits(page)
    assert covered(page, ".trip-row") == [] and covered(page, ".foot") == []
    page.goto("/monitor")
    page.locator(".run summary").first.click()
    expect(page.get_by_role("link", name=f"Open {name}").first).to_be_visible()
    fits(page)
    later = page.get_by_text(re.compile("^Then trip-"))
    expect(later).to_have_count(5)
    page.get_by_role("button", name="Show 3 more").click()
    expect(later).to_have_count(8)


def test_a_search_that_listed_nothing_is_not_blamed_on_the_rules(page):
    def empty(trips):
        t = next(t for t in trips if t["trip"]["name"] == "denver-weekend")
        t |= {"best": None, "none_listed": True, "dates": {"total": 3, "failed": 0}, "one_way": {"total": 0, "failed": 0, "price": None}}
    change(page, "**/api/trips", empty)
    page.goto("/")
    row = page.locator(".trip-row", has_text="denver-weekend")
    row.click()
    expect(row).to_contain_text("No flights listed")
    expect(page.get_by_text("The search worked and listed no flights.")).to_be_visible()


@pytest.mark.parametrize("width", [320, 390])
def test_the_form_of_a_trip_with_several_stops_fits_a_phone(page, width):
    page.set_viewport_size({"width": width, "height": 844})
    change(page, "**/api/trips/west-coast", lambda t: (t.update(target_price=24999.99), t["tour"]["places"][0].update(place="TRV")))
    page.goto("/edit?name=west-coast")
    city = page.get_by_role("combobox", name="Stop 1")
    expect(city).to_have_value("Thiruvananthapuram")
    assert city.evaluate("e => e.scrollWidth <= e.clientWidth"), "the city's name is cut off"
    expect(page.locator(".save-bar")).to_contain_text("target $24,999.99")
    assert covered(page, ".stop") == [] and covered(page, ".four .pill") == [] and covered(page, ".ticks") == []
    fits(page)


def test_two_trips_that_start_in_the_same_city_go_by_their_own_names(page):
    def run(body):
        if body["runs"]:  # the list of alerts has none
            one = body["runs"][0] | {"status": "ok", "city": "Denver"}
            several = {"tour": True, "cities": ["Denver", "Seattle", "Miami"]}
            body["runs"] = [one | {"id": 901, "trip": "ski", "tour": False}, one | {"id": 902, "trip": "tour"} | several]
        body["upcoming"] = [{"id": t, "trip": t, "next_run": "2038-01-01T07:00:00Z", "waiting_until": None, "paid_limit": 0,
                             "trip_limit": 0} for t in ("ski", "tour")]
    change(page, "**/api/jobs?*", run)
    page.goto("/monitor")
    expect(page.get_by_label("What runs next")).to_contain_text("ski and tour. No paid checks.")
    expect(page.locator(".run").filter(has_text="Denver and 2 more stops").first).to_be_visible()


def test_the_first_and_last_day_show_their_year_on_a_small_phone(page):
    page.set_viewport_size({"width": 320, "height": 700})
    page.goto("/edit?name=denver-weekend")
    page.get_by_role("button", name="I’m flexible").click()
    for name in ("Leave no earlier than", "Leave no later than"):
        assert page.get_by_label(name).bounding_box()["width"] > 130


def new_trip(page, name: str) -> None:
    page.goto("/edit")
    for side, city in (("From", "Boston"), ("To", "Denver")):
        page.get_by_role("combobox", name=side, exact=True).fill(city)
        page.get_by_role("option", name=city).first.click()
    page.get_by_label("Trip name").fill(name)


@WIDTHS
def test_two_weeks_are_chosen_from_price_estimates(page, size):
    page.set_viewport_size(size)
    asked = []

    def estimates(route):
        """In place of Google's price calendar: a trip a day, the 5th unknown, dearer each day. The five best are ours."""
        asked.append(route.request.post_data_json)
        days = [date(2038, 8, d) for d in range(1, 32)]
        trips = [{"depart": f"{d}", "ret": f"{d + timedelta(14)}", "price": None if d.day == 5 else 400 + 10 * d.day,
                  "days_off": [10, 10 if d.weekday() > 4 else 11]} for d in days]
        route.fulfill(json={"at": datetime.now().isoformat(), "failed": 0, "origin": None, "destination": None, "used": 1, "prices": trips})
    page.context.route("**/api/price-estimates", estimates)
    name = f"two-weeks-{size['width']}"
    new_trip(page, name)
    expect(page.get_by_role("heading", name="Time in Denver")).to_be_visible()  # weekends only
    page.get_by_role("button", name=re.compile("^2 weeks")).click()
    expect(page.get_by_role("heading", name="Time in Denver")).to_have_count(0)
    page.get_by_role("button", name="Change the fewest and most nights").click()
    expect(page.get_by_label("Stay at least, in nights")).to_have_value("14")
    page.get_by_role("button", name=re.compile("^2 weeks")).click()
    page.get_by_role("button", name="Use exact dates").click()
    page.get_by_label("Leave no earlier than").fill("2038-08-01")
    page.get_by_label("Leave no later than").fill("2038-08-31")
    page.get_by_role("button", name="Show price estimates, 1 paid search").click()

    calendar = page.get_by_role("group", name="Price estimates")
    expect(page.get_by_text("Choosing days here is free.")).to_be_visible()
    expect(calendar.locator("[aria-pressed=true]")).to_have_count(5)
    expect(calendar.get_by_role("button", name="Thu, Aug 5 to Thu, Aug 19, no estimate")).to_be_visible()
    calendar.get_by_role("button", name=re.compile("Tue, Aug 10 to Tue, Aug 24, about")).click()
    fits(page)
    page.get_by_role("button", name="Save trip").click()
    page.wait_for_url(f"**/trip?name={name}")
    expect(page.get_by_role("group", name="Dates").get_by_role("button")).to_have_count(6)
    assert len(asked) == 1  # choosing asked for nothing more
    page.get_by_role("link", name="Edit trip").click()
    expect(page.get_by_role("button", name=re.compile("^2 weeks"))).to_have_attribute("aria-pressed", "true")


@WIDTHS
def test_a_one_way_trip(page, size):
    page.set_viewport_size(size)
    name = f"one-way-{size['width']}"
    new_trip(page, name)
    page.get_by_role("button", name="One way", exact=True).click()
    expect(page.get_by_text("Target price, one way")).to_be_visible()
    expect(page.get_by_text("Flight home")).to_have_count(0)
    page.get_by_role("button", name="I know my dates").click()
    page.get_by_label("Leave", exact=True).fill("2038-02-09")
    page.get_by_role("button", name="Add another day").click()
    page.get_by_label("Leave", exact=True).nth(1).fill("2038-02-11")
    fits(page)
    page.get_by_role("button", name="Save trip").click()
    page.wait_for_url(f"**/trip?name={name}")
    expect(page.get_by_role("group", name="Days").get_by_role("button")).to_have_count(2)
    expect(page.get_by_role("group", name="Days")).to_contain_text("Not searched")
    fits(page)
    page.get_by_role("link", name="Edit trip").click()
    expect(page.get_by_role("button", name="One way", exact=True)).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_label("Leave", exact=True)).to_have_count(2)


@WIDTHS
def test_a_trip_that_makes_the_most_of_a_holiday(page, size):
    """Every trip of 4 to 9 nights that is away on it or flies home that day, all searched for nothing."""
    page.set_viewport_size(size)
    name = f"holiday-{size['width']}"
    new_trip(page, name)
    pick = page.get_by_label("Around a holiday")
    expect(pick.locator("option", has_text="Presidents")).to_have_count(1)  # the list has loaded
    pick.select_option(index=pick.locator("option").count() - 1)
    expect(page.get_by_text("39 trips, all searched in full")).to_be_visible()
    expect(page.get_by_text("Searching is free.")).to_be_visible()
    expect(page.get_by_text(re.compile("Leaving after 6 PM takes no day off"))).to_be_visible()
    fits(page)
    page.get_by_role("button", name="Save trip").click()
    page.wait_for_url(f"**/trip?name={name}")
    expect(page.get_by_role("group", name="Dates").get_by_role("button").first).to_be_visible()
    fits(page)
    page.get_by_role("link", name="Edit trip").click()
    expect(page.get_by_text("39 trips, all searched in full")).to_be_visible()
    page.get_by_role("button", name="Choose months").click()
    expect(page.get_by_role("group", name="Months you could leave in")).to_be_visible()


@pytest.mark.parametrize("other", ["Weekend", "One way"])
def test_a_holiday_is_dropped_with_the_length_of_stay(page, other):
    """It stayed in the form, which then said every day was searched, while the saved trip had no days."""
    new_trip(page, f"dropped-{other[:3].lower()}")
    pick = page.get_by_label("Around a holiday")
    expect(pick.locator("option", has_text="Presidents")).to_have_count(1)
    pick.select_option(index=pick.locator("option").count() - 1)
    expect(page.get_by_text("39 trips, all searched in full")).to_be_visible()
    page.get_by_role("button", name=other, exact=True).click()
    expect(page.get_by_text("Choose at least one month.")).to_be_visible()
    expect(page.get_by_role("group", name="Months you could leave in")).to_be_visible()


def test_the_price_calendar_fits_the_smallest_phone(page):
    """Two weeks take "10–11" days off, and a fare can have five digits."""
    page.set_viewport_size({"width": 320, "height": 800})

    def estimates(route):
        days = [date(2038, 8, d) for d in range(1, 32)]
        route.fulfill(json={"at": datetime.now().isoformat(), "failed": 0, "origin": None, "destination": None, "used": 1, "prices": [
            {"depart": f"{d}", "ret": f"{d + timedelta(14)}", "price": 1284 + 700 * d.day, "days_off": [10, 11]} for d in days]})
    page.context.route("**/api/price-estimates", estimates)
    new_trip(page, "small-calendar")
    page.get_by_role("button", name=re.compile("^2 weeks")).click()
    page.get_by_role("button", name="Use exact dates").click()
    page.get_by_label("Leave no earlier than").fill("2038-08-01")
    page.get_by_label("Leave no later than").fill("2038-08-31")
    page.get_by_role("button", name="Show price estimates, 1 paid search").click()
    calendar = page.get_by_role("group", name="Price estimates")
    expect(calendar.get_by_role("button")).to_have_count(31)
    assert calendar.evaluate("""e => [...e.querySelectorAll('button.d')].filter(d => d.scrollWidth > d.clientWidth)
        .map(d => `${d.innerText.replaceAll('\\n', ' ')}: ${d.scrollWidth} in ${d.clientWidth}`)""") == []
    fits(page)


def test_the_tab_icon_follows_the_light_or_dark_setting(page: Page):
    icon = page.locator("link[rel~=icon]")

    def is_drawn(name: str, color: str):
        expect(icon).to_have_count(1)
        expect(icon).to_have_attribute("href", re.compile(f"icon-{name}"))
        assert f'color="{color}"' in page.request.get(icon.evaluate("l => l.href")).text()

    page.emulate_media(color_scheme="light")
    page.goto("/")
    expect(page.locator("header .logo")).to_be_visible()
    is_drawn("light", "#161616")
    page.emulate_media(color_scheme="dark")  # the computer turns dark in the evening, with the tab still open
    is_drawn("dark", "#f2f2f0")
    page.locator("header").get_by_role("link", name="Settings").click()
    page.wait_for_url("**/settings")
    page.get_by_label("Theme").first.select_option("day")  # the app's own theme doesn't change the tab
    is_drawn("dark", "#f2f2f0")


@WIDTHS
def test_a_plan_that_is_not_the_cheapest_can_be_watched_and_found_again(page, size):
    page.set_viewport_size(size)
    page.goto("/trip?name=west-coast")
    plans, watched = page.get_by_role("group", name="Ways to spend your nights"), page.get_by_role("region", name="The plan you watch")
    expect(plans.get_by_role("button", pressed=True)).to_contain_text("Denver 4")
    plans.get_by_role("button", name="Denver 3, Seattle 4, Los Angeles 3").click()
    page.get_by_role("button", name="Watch this plan").click()
    expect(watched).to_contain_text("You’re watching this plan")
    expect(watched).to_contain_text("$540, not confirmed by the airlines yet")
    fits(page)
    page.reload()
    expect(watched).to_contain_text("You’re watching: Denver 3, Seattle 4, Los Angeles 3, Mar 6 to Mar 16")
    expect(page.get_by_role("button", name="Watch this plan instead")).to_be_visible()
    fits(page)
    watched.get_by_role("button", name="Show its flights").click()
    expect(watched).to_contain_text("You’re watching this plan")
    expect(page.locator(".price")).to_contain_text("$540")
    watched.get_by_role("button", name="Stop watching").click()
    expect(watched).to_be_hidden()


@WIDTHS
@pytest.mark.parametrize("name, what, first, other, when, shown", [
    ("denver-weekend", "these flights", "7 AM to 10 AM", "12 PM to 3 PM", "Fri, Jan 15 to Sun, Jan 17", "$295"),
    ("denver-one-way", "this flight", "7 AM to 10 AM", "12 PM to 3 PM", "Fri, Jan 15", "$150")])
def test_flights_are_watched_the_same_way_on_a_round_trip_and_one_way(page, size, name, what, first, other, when, shown):
    page.set_viewport_size(size)
    page.goto(f"/trip?name={name}")
    watched, panel = page.get_by_role("region", name="The flights you watch"), page.locator("section.flights")
    if name == "denver-weekend":
        page.get_by_role("button", name="View flights").click()
    expect(panel.locator(".leg .path svg").first).to_be_visible()  # the flight's arc
    expect(panel.get_by_role("button", name=re.compile(first))).to_have_attribute("aria-pressed", "true")
    panel.get_by_role("button", name=re.compile(other)).click()
    expect(panel.locator(".picked-row")).to_contain_text(shown)
    expect(panel.get_by_text(re.compile("^The search price (fell|had fallen) from"))).to_be_visible()
    expect(watched).to_have_count(0)
    panel.get_by_role("button", name=f"Watch {what}").click()
    expect(watched).to_contain_text(f"You’re watching {what}")
    expect(watched).to_contain_text("Not confirmed by the airline yet")
    fits(page)
    page.get_by_role("group", name="Da").get_by_role("button", name=re.compile("Jan 8")).click()
    expect(watched).to_contain_text(f"You’re watching: {when}, ")
    watched.get_by_role("button", name=re.compile("Show its flights")).click()
    expect(watched).to_contain_text(f"You’re watching {what}")
    expect(panel.get_by_role("button", name=re.compile(other))).to_have_attribute("aria-pressed", "true")
    fits(page)
    watched.get_by_role("button", name=re.compile("Stop watching")).click()
    expect(watched).to_have_count(0)
    expect(panel.get_by_role("button", name=f"Watch {what}")).to_be_visible()


@WIDTHS
@pytest.mark.parametrize("name, what, other, cost, sent", [
    ("denver-weekend", "flights", "12 PM to 3 PM", 4,
     {"flights": "UA103@2038-01-15T12:00 || UA203@2038-01-17T17:00", "ticketing": "separate_tickets"}),
    ("denver-one-way", "flight", "12 PM to 3 PM", 2, {"flights": "UA103@2038-01-15T12:00", "ticketing": "single_ticket"})])
def test_the_flights_on_the_page_are_the_ones_that_are_confirmed(page, server, size, name, what, other, cost, sent):
    page.set_viewport_size(size)
    asked, done = [], {"id": 999, "job": "verify", "trip": name, "trigger": "manual", "status": "ok", "detail": "", "serp_calls": cost,
                       "started_at": "2038-01-01T12:00:00", "finished_at": "2038-01-01T12:01:00", "run_id": None}
    budget = httpx.get(f"{server}/api/budget").json() | {"key_configured": True, "remaining": 100, "manual_available": 100}
    page.route("**/api/budget*", lambda route: route.fulfill(json=budget))
    page.route(f"**/api/trips/{name}/jobs", lambda route: (asked.append(route.request.post_data_json), route.fulfill(json=done)))
    page.route("**/api/jobs/999", lambda route: route.fulfill(json=done))
    page.goto(f"/trip?name={name}")
    these = page.get_by_role("radio", name=f"Confirm the {what} you’re looking at")
    if what == "flights":
        expect(these).to_have_count(0)  # only while flights are open
        page.get_by_role("button", name="View flights").click()
    page.locator("section.flights").get_by_role("button", name=re.compile(other)).click()
    these.check()
    expect(page.get_by_text(f"Up to {cost} paid checks")).to_be_visible()
    fits(page)
    page.get_by_role("button", name="Confirm", exact=True).click()
    expect(page.get_by_role("button", name="Confirm", exact=True)).to_be_enabled()
    assert asked == [{"kind": "verify", "selection": sent}]
    expect(page.locator("section.flights").get_by_role("button", name=re.compile(other))).to_have_attribute("aria-pressed", "true")


def test_flights_still_loading_cannot_be_confirmed(page, server):
    """The ones picked before stay on the page until the new ones load. Confirming then would pay to check the wrong flights."""
    budget, held = httpx.get(f"{server}/api/budget").json() | {"key_configured": True, "remaining": 100, "manual_available": 100}, []
    page.route("**/api/budget*", lambda route: route.fulfill(json=budget))
    page.goto("/trip?name=denver-weekend")
    page.get_by_role("button", name="View flights").click()
    page.get_by_role("radio", name="Confirm the flights you’re looking at").check()
    confirm = page.get_by_role("button", name="Confirm", exact=True)
    expect(confirm).to_be_enabled()
    page.route(re.compile(r"/flights\?.*out=UA103"), lambda route: held.append(route))
    page.locator("section.flights").get_by_role("button", name=re.compile("12 PM to 3 PM")).click()
    expect(page.get_by_text("Loading the flights you picked.")).to_be_visible()
    expect(confirm).to_be_disabled()
    held[0].continue_()
    expect(confirm).to_be_enabled()
    expect(page.get_by_text("UA103 on")).to_be_visible()


def test_a_one_way_day_without_flights_has_none_to_confirm(page, server):
    budget = httpx.get(f"{server}/api/budget").json() | {"key_configured": True, "remaining": 100, "manual_available": 100}
    page.route("**/api/budget*", lambda route: route.fulfill(json=budget))
    page.goto("/trip?name=denver-one-way")
    these, days = page.get_by_role("radio", name="Confirm the flight you’re looking at"), page.get_by_role("group", name="Days")
    these.check()
    days.get_by_role("button", name=re.compile("Jan 22")).click()
    expect(these).to_have_count(0)
    days.get_by_role("button", name=re.compile("Jan 8")).click()
    expect(these).to_have_count(1)


def test_a_one_way_price_just_confirmed_is_in_its_history(page, server):
    budget = httpx.get(f"{server}/api/budget").json() | {"key_configured": True, "remaining": 100, "manual_available": 100}
    done = {"id": 999, "job": "verify", "trip": "denver-one-way", "trigger": "manual", "status": "ok", "detail": "", "serp_calls": 2,
            "started_at": "2038-01-01T12:00:00", "finished_at": "2038-01-01T12:01:00", "run_id": None}
    page.route("**/api/budget*", lambda route: route.fulfill(json=budget))
    page.route("**/api/trips/denver-one-way/jobs", lambda route: route.fulfill(json=done))
    page.route("**/api/jobs/999", lambda route: route.fulfill(json=done))
    page.goto("/trip?name=denver-one-way")
    page.get_by_role("radio", name="Confirm the flight you’re looking at").check()
    with page.expect_response(re.compile("/one-way-prices")):  # asked for again, though no new search ran
        page.get_by_role("button", name="Confirm", exact=True).click()


def test_a_plan_still_loading_cannot_be_confirmed_or_watched(page, server):
    budget, held = httpx.get(f"{server}/api/budget").json() | {"key_configured": True, "remaining": 100, "manual_available": 100}, []
    page.route("**/api/budget*", lambda route: route.fulfill(json=budget))
    page.goto("/trip?name=west-coast")
    page.get_by_role("radio", name="Confirm the plan you’re looking at").check()
    confirm = page.get_by_role("button", name="Confirm", exact=True)
    expect(confirm).to_be_enabled()
    page.route(re.compile(r"/tour\?plan="), lambda route: held.append(route))
    page.get_by_role("group", name="Ways to spend your nights").get_by_role("button", name="Denver 3, Seattle 4, Los Angeles 3").click()
    expect(confirm).to_be_disabled()
    expect(page.get_by_role("button", name="Watch this plan")).to_be_disabled()
    held[0].continue_()
    expect(page.locator(".price")).to_contain_text("$540")
    expect(confirm).to_be_enabled()


def test_the_plan_on_the_page_is_the_one_that_is_confirmed(page, server):
    """Confirming is a paid check, so only what the page asks for is looked at."""
    asked, done = [], {"id": 999, "job": "verify", "trip": "west-coast", "trigger": "manual", "status": "ok", "detail": "", "serp_calls": 8,
                       "started_at": "2038-01-01T12:00:00", "finished_at": "2038-01-01T12:01:00", "run_id": None}
    budget = httpx.get(f"{server}/api/budget").json() | {"key_configured": True, "remaining": 100, "manual_available": 100}
    page.route("**/api/budget*", lambda route: route.fulfill(json=budget))
    page.route("**/api/trips/west-coast/jobs", lambda route: (asked.append(route.request.post_data_json), route.fulfill(json=done)))
    page.route("**/api/jobs/999", lambda route: route.fulfill(json=done))
    page.goto("/trip?name=west-coast")
    page.get_by_role("group", name="Ways to spend your nights").get_by_role("button", name="Denver 3, Seattle 4, Los Angeles 3").click()
    expect(page.locator(".price")).to_contain_text("$540")
    page.get_by_role("radio", name="Confirm the plan you’re looking at").check()
    expect(page.get_by_text("so 8 for the whole plan")).to_be_visible()
    expect(page.get_by_text("Up to 8 paid checks")).to_be_visible()
    page.get_by_role("button", name="Confirm", exact=True).click()
    expect(page.locator(".price")).to_contain_text("$540")  # still the plan that was picked
    expect(page.get_by_role("button", name="Confirm", exact=True)).to_be_enabled()
    [job] = asked
    assert job["kind"] == "verify" and "1-4" in job["selection"]["plan"] and len(job["selection"]["tickets"]) == 4
