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
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page, expect
from seed import ROOT, seed

DESKTOP, PHONE = {"width": 1280, "height": 900}, {"width": 390, "height": 844}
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
    page.get_by_label("Leave", exact=True).fill("2038-03-06")
    page.get_by_label("Fly home", exact=True).fill("2038-03-10")
    page.get_by_label("Trip name").fill(name)
    expect(page.get_by_text("You asked for 6 nights, but these dates leave room for 4.")).to_be_visible()
    save = page.get_by_role("button", name="Save trip")
    expect(save).to_be_disabled()
    page.get_by_label("Fly home", exact=True).fill("2038-03-14")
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
    page.get_by_label("Leave", exact=True).fill("2038-03-06")
    page.get_by_label("Fly home", exact=True).fill("2038-03-14")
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
