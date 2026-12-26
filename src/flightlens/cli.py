"""FlightLens CLI."""
from __future__ import annotations

import os
from datetime import date, datetime
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from flightlens.carry_on import CarryOnRules
from flightlens.config import TripConfig
from flightlens.filters import evaluate_offer
from flightlens.models import CarryOn, Ticketing
from flightlens.search import RETRY_AFTER_S, PairStatus, TripSearchResult, run_trip_search

app = typer.Typer(help="FlightLens — personal cash (and later award) flight search.", no_args_is_help=True)
console = Console()

CARRY = {CarryOn.INCLUDED: "[green]✓[/]", CarryOn.UNKNOWN: "[yellow]?[/]", CarryOn.EXCLUDED: "[red]✗[/]"}
STATUS = {PairStatus.OK: "[green]ok[/]", PairStatus.PARTIAL: "[yellow]partial — a search failed[/]",
          PairStatus.NO_MATCH: "[dim]nothing meets rules[/]", PairStatus.NO_RESULTS: "[dim]no flights[/]",
          PairStatus.SOURCE_ERROR: "[red]SOURCE ERROR — unknown[/]"}
TICKET = {Ticketing.SINGLE_TICKET: "1 ticket", Ticketing.SEPARATE_TICKETS: "2 one-ways"}


def _root() -> Path:
    return Path(os.environ.get("FLIGHTLENS_HOME", Path.cwd()))


def _trip(name: str) -> TripConfig:
    from flightlens import services
    trips = services.all_trips(_store(), services.Paths(_root()))
    if name not in trips:
        raise typer.BadParameter(f"unknown trip {name!r}; configured: {', '.join(trips)}")
    return trips[name]


def _one_stop(name: str) -> TripConfig:
    """These commands work with pairs of dates, which a trip with several stops doesn't have."""
    t = _trip(name)
    if t.tour:
        raise typer.BadParameter("trips with several stops are searched in the dashboard: flightlens serve")
    return t


def _store():
    from flightlens.storage import Store
    return Store(_root() / "data" / "flightlens.db")


def _vs_target(price: float, target: float | None) -> str:
    if target is None:
        return ""
    diff = price - target
    return f"[green]−${-diff:,.0f}[/]" if diff <= 0 else f"[red]+${diff:,.0f}[/]"


@app.command()
def trips():
    """List configured trips (stored in data/flightlens.db; first imported from config/trips.yaml)."""
    from flightlens import services
    for name, t in services.all_trips(_store(), services.Paths(_root())).items():
        console.print(f"[bold]{name}[/]  {t.origin}→{t.destination}  target={t.target_price or '—'}")


@app.command()
def search(
    trip: str,
    all_: bool = typer.Option(False, "--all", help="Also show rejected options and why."),
    round_trip: bool = typer.Option(True, help="Also run single-ticket round-trip searches (more requests)."),
    top: int = typer.Option(10, help="How many top options to list."),
    expand: int = typer.Option(5, help="Outbound flights expanded per round-trip search (1–10)."),
    save: bool = typer.Option(True, help="Record this run in data/flightlens.db."),
    verify_top: int = typer.Option(0, "--verify", help="Then seller-check the N cheapest options via SerpApi."),
    max_calls: int = typer.Option(12, help="SerpApi search budget for --verify."),
):
    """Search every date pair of a trip and rank options that meet its rules."""
    t = _one_stop(trip)
    rules = CarryOnRules.load(_root() / "config" / "carry_on.yaml")
    from flightlens.providers.fli_provider import FliProvider

    with console.status("searching…") as status:
        from flightlens import services
        res = run_trip_search(t, FliProvider(), rules, include_round_trip=round_trip, top_n=expand,
                              progress=lambda m: status.update(f"searching {m}"), cal=services.work_calendar(_store()),
                              retry_after=RETRY_AFTER_S)
    _print_result(res, top=top, show_rejected=all_)
    run_id = None
    if save:
        run_id = _store().save_run(res)
        console.print(f"[dim]saved run #{run_id} to data/flightlens.db[/]")
    if verify_top:
        evals = [e for p in res.pairs for e in p.passing + p.rejected]
        _verify(t, evals, run_id, verify_top, max_calls)


@app.command()
def verify(
    trip: str,
    top: int = typer.Option(3, help="How many of the cheapest options to check."),
    max_calls: int = typer.Option(12, help="SerpApi search budget for this command (free plan: 250/month)."),
):
    """Seller-check the cheapest options from the last saved search: airline-direct price, fare, carry-on."""
    t = _one_stop(trip)
    latest = _store().latest_run(trip)
    if not latest:
        raise typer.BadParameter(f"no saved search for {trip}; run `flightlens search {trip}` first")
    run_id, started, offers = latest
    console.print(f"[dim]using search run #{run_id} from {started[:16]} — Fli prices may have moved since[/]")
    rules = CarryOnRules.load(_root() / "config" / "carry_on.yaml")
    from flightlens import services
    cal = services.work_calendar(_store())
    evals = [evaluate_offer(o, [t.outbound, t.return_], t.prefs, rules, cal) for o in offers]
    _verify(t, evals, run_id, top, max_calls)


def _verify(t: TripConfig, evals, run_id, top: int, max_calls: int) -> None:
    from flightlens import services
    from flightlens.verify.serpapi import SerpApiError
    from flightlens.verify.verifier import calls_needed, select_candidates

    paths, store = services.Paths(_root()), _store()
    b = services.current_budget(store, paths)
    if max_calls > b.manual_available:
        console.print(f"[yellow]monthly budget: only {b.manual_available} SerpApi call(s) left ({b.used}/{b.cap} used)[/]")
        max_calls = b.manual_available
    try:
        services.serp_client(store, paths, max_calls, "cli")
    except SerpApiError as e:
        raise typer.BadParameter(str(e)) from None
    candidates = select_candidates(evals, limit=top, max_calls=max_calls)
    if not candidates:
        console.print("nothing to verify (no options pass the rules, or the budget is too small)")
        return
    planned = sum(calls_needed(e.offer) for e in candidates)
    console.print(f"checking {len(candidates)} option(s), at most {planned} SerpApi searches (shared flights are checked once)…")
    with console.status("verifying…") as status:
        results, client, _ = services.verify_candidates(store, paths, t, evals, run_id, top, max_calls, "cli",
                                                     progress=status.update)
    _print_verifications(t, results)
    try:
        left = (services.reconcile_provider_usage(store, paths) or {}).get("plan_searches_left")
        console.print(f"[dim]SerpApi: {client.calls} paid call(s), {client.cache_hits} from cache; "
                      f"{left} left this month (SerpApi's count)[/]")
    except SerpApiError:
        console.print(f"[dim]SerpApi: {client.calls} paid call(s), {client.cache_hits} from cache[/]")


VSTATUS = {"verified": "[green]airline-direct ✓[/]", "no_qualifying_fare": "[yellow]no airline fare w/ carry-on[/]",
           "not_found": "[dim]flights not found[/]", "source_error": "[red]SOURCE ERROR[/]"}


def _print_verifications(t: TripConfig, results) -> None:
    order = sorted(results, key=lambda v: (v.price is None, v.price or v.offer.price))
    tbl = Table(title="Seller check (SerpApi booking options)", header_style="bold", show_lines=True)
    for col in ("Search $", "Airline $", "vs target", "Fare", "Bag", "Status", "Itinerary / notes"):
        tbl.add_column(col)
    for v in order:
        notes = [i.summary() for i in v.offer.itineraries]
        for tk in v.tickets:
            tp = tk.cheapest_third_party
            if tp and tk.chosen and tp.price < tk.chosen.price:
                notes.append(f"[dim]cheaper via {tp.seller} ${tp.price:,.0f} (OTA — excluded)[/]")
            if tk.found and not tk.chosen:
                fares = ", ".join(f"{q.fare_name or q.seller} ${q.price:,.0f} bag:{q.carry_on}" for q in tk.quotes if q.airline_direct)
                notes.append(f"[dim]airline fares: {fares or 'none sold direct'}[/]")
        if v.error:
            notes.append(f"[red]{v.error}[/]")
        price = v.price
        tbl.add_row(f"${v.offer.price:,.0f}", f"${price:,.0f}" if price is not None else "—",
                    _vs_target(price, t.target_price) if price is not None else "",
                    v.fares if price is not None else "", CARRY[v.carry_on] if price is not None else "",
                    VSTATUS[v.status], "\n".join(notes))
    console.print(tbl)
    console.print("[dim]Airline $ = cheapest fare sold by the airline itself that meets your carry-on rule, as Google "
                  "Flights reports it right now. Confirm on the airline site before booking.[/]")


def _print_result(res: TripSearchResult, top: int, show_rejected: bool) -> None:
    t = res.trip
    console.rule(f"[bold]{t.name}[/]  {t.origin} ⇄ {t.destination}")
    summary = Table(show_lines=False, header_style="bold")
    for col in ("Dates", "Best", "vs target", "Ticketing", "Bag", "Best option", "Status"):
        summary.add_column(col, no_wrap=col not in ("Best option",))
    for p in res.pairs:
        b = p.best
        dates = f"{p.dates[0]:%a %b %d} – {p.dates[1]:%a %b %d}"
        if b:
            summary.add_row(dates, f"${b.offer.price:,.0f}", _vs_target(b.offer.price, t.target_price),
                            TICKET[b.offer.ticketing], CARRY[b.carry_on],
                            "\n".join(i.summary() for i in b.offer.itineraries), STATUS[p.status])
        else:
            summary.add_row(dates, "—", "", "", "", f"[dim]{len(p.rejected)} rejected[/]", STATUS[p.status])
    console.print(summary)

    ranked = sorted((e for p in res.pairs for e in p.passing), key=lambda e: e.offer.price)[:top]
    if ranked:
        tbl = Table(title=f"Top {len(ranked)} options", header_style="bold", show_lines=True)
        for col in ("#", "Price", "Ticketing", "Bag", "Itinerary"):
            tbl.add_column(col)
        for n, e in enumerate(ranked, 1):
            tbl.add_row(str(n), f"${e.offer.price:,.0f}", TICKET[e.offer.ticketing], CARRY[e.carry_on],
                        "\n".join(i.summary() for i in e.offer.itineraries))
        console.print(tbl)

    if show_rejected:
        for p in res.pairs:
            if not p.rejected:
                continue
            tbl = Table(title=f"Rejected — {p.dates[0]:%b %d} – {p.dates[1]:%b %d} (cheapest 5)", header_style="bold")
            tbl.add_column("Price")
            tbl.add_column("Itinerary")
            tbl.add_column("Why")
            for e in p.rejected[:5]:
                tbl.add_row(f"${e.offer.price:,.0f}", "\n".join(i.summary() for i in e.offer.itineraries),
                            "\n".join(e.reasons))
            console.print(tbl)

    errs = [e for p in res.pairs for e in p.errors]
    if errs:
        console.print(f"[red]{len(set(errs))} search(es) failed — affected dates are UNKNOWN, not sold out:[/]")
        for e in sorted(set(errs)):
            console.print(f"  [red]•[/] {e}")
    for ref in t.reference_observations:
        console.print(f"[dim]reference (historical, not current): ${ref.price:,.0f} — {ref.description}"
                      f"{f' ({ref.observed})' if ref.observed else ''}[/]")
    console.print("[dim]Prices: Google Flights via Fli, live at search time; seller NOT verified "
                  "(could be airline or OTA). Bag: ✓ included / ? unknown / ✗ excluded per config/carry_on.yaml. "
                  "2 one-ways = separate tickets, no protection if a delay breaks the trip.[/]")


@app.command()
def history(trip: str):
    """Best qualifying price per date pair across saved runs."""
    rows = _store().best_price_history(trip)
    if not rows:
        console.print("no saved runs yet")
        return
    tbl = Table(header_style="bold")
    for col in ("Dates", "Run", "Best", "Carriers", "Status"):
        tbl.add_column(col)
    for r in rows:
        price = f"${r['best_price']:,.0f}" if r["best_price"] is not None else "—"
        tbl.add_row(f"{r['depart']} – {r['ret']}", r["run_at"][:16], price, r["best_carriers"] or "",
                    STATUS[PairStatus(r["status"])])
    console.print(tbl)
    quotes = _store().quotes(trip)
    if quotes:
        console.print("[bold]Manual quotes (user reported)[/]")
        for q in quotes:
            console.print(f"  {q['depart']} – {q['ret']}  ${q['price']:,.0f}  {q['seller']}  {q['note'] or ''}  [dim]{q['created_at']}[/]")


@app.command()
def quote(trip: str, depart: str = typer.Option(..., help="YYYY-MM-DD"), ret: str = typer.Option(..., "--return", help="YYYY-MM-DD"),
          price: float = typer.Option(...), seller: str | None = typer.Option(None, help="Defaults to Settings → quote seller."),
          note: str = ""):
    """Record a price you saw yourself (e.g. a card travel portal or an airline site)."""
    from flightlens.settings import Defaults
    _trip(trip)
    seller = seller or Defaults.load(_store()).quote_seller
    if not seller:
        raise typer.BadParameter("pass --seller, or set a default quote seller in Settings")
    _store().add_quote(trip, date.fromisoformat(depart), date.fromisoformat(ret), price, seller, note or None)
    console.print(f"recorded ${price:,.0f} from {seller} for {depart} – {ret} (user reported)")


@app.command("export")
def export_cmd(path: Annotated[Path, typer.Argument(help="Where to write the JSON bundle.")] = Path("flightlens-export.json")):
    """Export every trip and setting (backup, or to move to a server). Keep the file private."""
    import json

    from flightlens import services
    from flightlens.settings import export_bundle
    store = _store()
    services.all_trips(store, services.Paths(_root()))
    bundle = export_bundle(store)
    path.write_text(json.dumps(bundle, indent=2))
    console.print(f"wrote {len(bundle['trips'])} trip(s) and {len(bundle['settings'])} setting(s) to {path}")


@app.command("import")
def import_cmd(path: Path):
    """Import trips/settings from an export (.json) or a trips file (.yaml, see config/trips.example.yaml)."""
    import json

    import yaml

    from flightlens.settings import import_bundle
    text = path.read_text()
    bundle = json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)
    summary = import_bundle(_store(), bundle)
    console.print(f"imported {summary['trips']} trip(s) and {summary['settings']} setting(s)")


@app.command()
def backup():
    """Back up everyone's data now, as the server does every night (README, "Backups")."""
    from flightlens import offsite, services
    if not offsite.is_on():
        console.print("Backups aren't set up here (BACKUP_* settings).")
        raise typer.Exit(1)
    paths = services.Paths(_root())
    ok = offsite.back_up(paths)
    console.print("Backed up." if ok else f"[red]{offsite.status(paths)['problem']}[/]")
    raise typer.Exit(0 if ok else 1)


@app.command()
def restore(key: Annotated[Path, typer.Option(help="The backup key file.")],
            to: Annotated[Path | None, typer.Option(help="An empty folder to restore into.")] = None,
            name: Annotated[str | None, typer.Option(help="Which copy (see --show). Default: the newest complete one.")] = None,
            show: Annotated[bool, typer.Option("--show", help="Only list the stored copies.")] = False):
    """Open a backup into an empty folder and check it. Never touches live data (README, "Backups")."""
    from flightlens import offsite
    try:
        if show:
            for c in offsite.Storage().copies():
                console.print(f"{c['name']}  {c['size'] / 1e6:.1f} MB")
            return
        if to is None:
            raise offsite.BackupError("Say where to restore with --to, an empty folder.")
        found, files = offsite.restore(key, to, name, say=console.print)
    except (offsite.BackupError, OSError) as e:
        console.print(f"[red]{e}[/]")
        raise typer.Exit(1) from None
    console.print(f"Restored {found} into {to}. Every row count matches.")
    for file, tables in files.items():
        console.print(f"  {file}: {sum(tables.values())} rows in {len(tables)} tables")


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8000,
          scheduler: bool = typer.Option(True, help="Run scheduled tracking in this process."),
          dev: bool = typer.Option(False, help="Allow the Next.js dev server (localhost:3000) to call the API.")):
    """Run the dashboard + API (and the scheduler) at http://HOST:PORT."""
    import uvicorn

    from flightlens import services
    from flightlens.scheduler import Scheduler
    from flightlens.web.api import UI_DIR, create_app

    paths = services.Paths(_root())
    services.prepare_stores(paths)
    sched = Scheduler(paths) if scheduler else None
    if sched:
        sched.start()
        for j in sched.upcoming(paths):
            console.print(f"[dim]scheduled: {j['id']} next {j['next_run']}[/]")
    if not UI_DIR.exists():
        console.print("[yellow]UI not built yet: run `npm run build` in web/ (API still available at /api)[/]")
    console.print(f"FlightLens at http://{host}:{port}")
    from flightlens.web import auth
    require = os.environ.get("FLIGHTLENS_REQUIRE_ACCESS") == "1"
    verifier = auth.from_env() if require else None
    owner_email = os.environ.get("FLIGHTLENS_OWNER_EMAIL")
    if require and not (verifier and owner_email):
        console.print("[red]FLIGHTLENS_REQUIRE_ACCESS=1 but CF_ACCESS_TEAM_DOMAIN, CF_ACCESS_AUD or FLIGHTLENS_OWNER_EMAIL is not set: "
                      "every route but /health will answer 503[/]")
    try:
        uvicorn.run(create_app(paths, scheduler=sched, dev_cors=dev, require_access=require, verifier=verifier,
                               owner_email=owner_email),
                    host=host, port=port, log_level="warning", proxy_headers=True)
    finally:
        if sched:
            sched.shutdown()


@app.command()
def home():
    """Run the server's free searches from this computer (setup: README, "Home searches")."""
    from dotenv import dotenv_values

    from flightlens.home import Helper, HomeError, KeepAwake, connect
    from flightlens.providers.fli_provider import FliProvider
    env = {**dotenv_values(_root() / ".env"), **os.environ}
    if not env.get("FLIGHTLENS_URL"):
        raise typer.BadParameter("set FLIGHTLENS_URL in .env")
    try:
        http = connect(env["FLIGHTLENS_URL"], env.get("HOME_ACCESS_CLIENT_ID"), env.get("HOME_ACCESS_CLIENT_SECRET"))
    except HomeError as e:
        raise typer.BadParameter(str(e)) from None
    Helper(http, FliProvider(), keep_awake=KeepAwake()).run(lambda s: print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {s}", flush=True))


def main():
    app()
