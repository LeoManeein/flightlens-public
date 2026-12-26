"""What an alert email looks like: subject, HTML and plain text. Tables and inline styles, because Gmail and Outlook drop most
other CSS. Nothing is loaded when the email is opened: its pictures travel
with it. Sizes, weights and colors are the app's (web/app/globals.css). Mail apps such as Gmail don't show an email's own font, so
the text falls back to the device's."""
from __future__ import annotations

import re
from html import escape

from flightlens.alerts import Alert, Choice, Story, money
from flightlens.email_graph import day, trend, words

LINK = re.compile(r"\[([^\]]+)\]\((https://[^)\s]+)\)")
INK, MUTED, LINE, FAINT = "#161616", "#5c5c59", "#d5d5d0", "#a9a9a3"
PANEL, CARD, ACCENT, HOT = "#f4f4f1", "#fbfbf9", "#ff5c1a", "#b23a05"
ICON, GRAPH = "flightlens-icon", "price-history"
FONT = "font-family:Geist,-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;font-variant-numeric:tabular-nums"
UNKNOWN = "This doesn't mean there are no flights. The prices are unknown until the next search, which tries again."
WHY = "You get this because email alerts are on in your FlightLens settings."
CHANGES = "Prices can change at any time. Check the price before you book."


def subject(alert: Alert) -> str:
    title = alert.title
    if alert.kind == "failure":
        title = title.split(": some searches failed")[0] + ": some prices couldn't be checked"
    text = f"{money(alert.story.price)} for {alert.story.route}, {verdict(alert.story)}" if alert.story else title
    return " ".join(text.split()).lstrip("✈⚠✅↓\ufe0f ").rstrip(", ")[:200]


def verdict(s: Story) -> str:
    """Why this price is worth an email, in a few words."""
    if s.was is not None:
        return f"down {money(s.was - s.price)}"
    if s.beat is not None and s.price < s.beat:
        return f"{money(s.beat - s.price)} below your best"
    return f"within your {money(s.target)} target" if s.target is not None else ""


def confirmed(s: Story) -> str:
    many = any(sum(f.price is not None for f in c.flights) > 1 for c in s.choices)
    return "Confirmed by the airlines." if many else "Confirmed by the airline."


def notes(s: Story) -> list[str]:
    """What the big price is compared with."""
    out = []
    if s.was is not None:
        out.append(f"It was {money(s.was)} at the last check. " + (f"Your best is still {money(s.beat)}." if s.beat is not None
                                                                  and s.beat <= s.price else "").strip())
    elif s.beat is not None and s.price < s.beat:
        out.append(f"Your best until now: {money(s.beat)}.")
    if s.target is not None:
        out.append(f"Your target: {money(s.target)}." + (" You're there." if s.price <= s.target else ""))
    return [x.strip() for x in out]


# ---- plain text ---------------------------------------------------------------------------------------

def plain(line: str) -> str:
    return LINK.sub(r"\1: \2", line).replace("**", "").replace("`", "")


def _choice_text(c: Choice, many: bool) -> list[str]:
    out = [(f"{money(c.price)}: " if many else "") + _dates(c)]
    for f in c.flights:
        out += [f"  {f.label}" + (f", {money(f.price)}" if f.price is not None else ""),
                *(f"    {x}" for x in (f.when, _about(f), f.url) if x)]
    return out + [f"  {x}" for x in (c.fares, *c.notes, c.url) if x] + [""]


def text(alert: Alert, site: str) -> str:
    s, out = alert.story, []
    if s:
        out = [f"{s.route}: {money(s.price)}" + (f", {verdict(s)}" if verdict(s) else ""), confirmed(s), *notes(s), ""]
        for c in s.choices:
            out += _choice_text(c, len(s.choices) > 1)
        if len(s.history) > 1:
            out += [f"Price history ({s.history_of})", f"  {trend(s.history)}", *(f"  {day(p)}: {money(p.price)}" for p in s.history), ""]
        out.append(CHANGES)
    else:
        out = [subject(alert), "", *([UNKNOWN, "", "What went wrong:"] if alert.kind == "failure" else []), *map(plain, alert.lines)]
    if alert.url:
        out += ["", f"Open FlightLens: {alert.url}"]
    return "\n".join([*out, "", WHY + (f" Turn them off: {site}/settings" if site else "")])


# ---- HTML ---------------------------------------------------------------------------------------------

def _e(x: str) -> str:
    return escape(x, quote=True)


def _p(html: str, size: int = 15, color: str = INK, top: int = 0, more: str = "") -> str:
    return f'<p style="margin:{top}px 0 0;font-size:{size}px;line-height:1.5;color:{color};{more}">{html}</p>'


def _table(rows: str, more: str = "") -> str:
    return f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="{more}">{rows}</table>'


def _card(html: str) -> str:
    return _table(f'<tr><td style="padding:16px 18px;background:{CARD};border:1px solid {LINE};border-radius:10px">{html}</td></tr>',
                  "margin-top:16px;border-collapse:separate")


def _h2(label: str) -> str:
    return f'<h2 style="margin:0;font-size:17px;line-height:1.4;letter-spacing:-.01em;font-weight:500;color:{INK}">{_e(label)}</h2>'


def _num(price: float, size: int) -> str:
    return f'<span style="font-size:{size}px;font-weight:600;letter-spacing:-.035em;line-height:1">{money(price)}</span>'


def _link(url: str, label: str) -> str:
    return (f'<a href="{_e(url)}" style="color:{INK};text-decoration:underline;text-decoration-color:{FAINT};'
            f'text-underline-offset:3px">{_e(label)}</a>')


def _dates(c: Choice) -> str:
    return c.dates + (f", {c.nights} night{'' if c.nights == 1 else 's'}" if c.nights is not None else "")


def _about(f) -> str:
    return ". ".join(x for x in (f.about, f.fares) if x)


def _choice(c: Choice, many: bool) -> str:
    out = (_p(_num(c.price, 23), more="margin-bottom:6px") if many else "") + _h2(_dates(c))
    rows = ""
    for f in c.flights:
        left = _p(_e(f.label), more="font-weight:500") + "".join(_p(_e(x), 13, MUTED) for x in (f.when, _about(f)) if x)
        if f.url:
            left += _p(_link(f.url, "See this ticket on Google Flights"), 13, top=2)
        price = _num(f.price, 18) if f.price is not None else ""
        edge = f"padding:12px 0;border-top:1px solid {LINE};vertical-align:top"
        rows += f'<tr><td style="{edge}">{left}</td><td align="right" style="{edge};color:{INK}">{price}</td></tr>'
    out += _table(rows, "margin-top:12px")
    out += "".join(_p(_e(x), 13, MUTED, 2) for x in (c.fares, *c.notes) if x)
    return _card(out + (_p(_link(c.url, "See these flights on Google Flights"), 13, top=8) if c.url else ""))


def _history(s: Story, graph: bool) -> str:
    """Without the graph, the prices are in words."""
    prices = _e(words(s.history))
    shown = (f'<img src="cid:{GRAPH}" width="420" alt="{prices}" style="display:block;width:100%;max-width:420px;height:auto;'
             f'margin:10px 0 8px;border:0;font-size:13px;line-height:1.5;color:{INK}">') if graph else _p(prices, 13, top=8)
    return _card(_h2("Price history") + _p(_e(trend(s.history)), top=6) + shown + _p(_e(s.history_of) + ".", 13, MUTED))


def _button(url: str, label: str) -> str:
    return (f'<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin-top:18px"><tr>'
            f'<td style="background:{ACCENT};border-radius:7px"><a href="{_e(url)}" style="display:inline-block;padding:9px 15px;'
            f'font-size:15px;font-weight:500;color:{INK};text-decoration:none">{_e(label)}</a></td></tr></table>')


def _line(line: str) -> str:
    """Alert lines use a little Markdown, for Discord. Everything else in them is plain text."""
    line = LINK.sub(rf'<a href="\2" style="color:{INK}">\1</a>', escape(line, quote=True))
    return _p(re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", line).replace("`", ""), top=8)


def _header() -> str:
    """The app's top bar."""
    return _table(f'<tr><td width="36" style="padding-bottom:13px;border-bottom:1px solid {LINE}">'
                  f'<img src="cid:{ICON}" width="36" height="36" alt="" style="display:block;border:0"></td>'
                  f'<td style="padding:0 0 13px 6px;border-bottom:1px solid {LINE};'
                  f'font-size:17px;font-weight:500;color:{INK}">FlightLens</td></tr>', "border-collapse:separate")


def html(alert: Alert, site: str, graph: bool = False) -> str:
    s, rest, peek = alert.story, "", ""
    big = f"line-height:1.2;letter-spacing:-.02em;font-weight:500;color:{INK}"
    if s:
        first = _p("Price alert", 13, MUTED) + f'<h1 style="margin:2px 0 0;font-size:24px;{big}">{_e(s.route)}</h1>'
        first += ('<p style="margin:10px 0 14px;font-size:64px;line-height:1;font-weight:600;letter-spacing:-.055em;'
                  f'color:{INK}">{money(s.price)}</p>')
        if verdict(s):
            first += _p(_e(verdict(s)[0].upper() + verdict(s)[1:]), 17, HOT, more="font-weight:500")
        first += "".join(_p(_e(x), 13, MUTED, 2) for x in [confirmed(s), *notes(s)])
        rest = "".join(_choice(c, len(s.choices) > 1) for c in s.choices) + (_history(s, graph) if len(s.history) > 1 else "")
        rest += _p(CHANGES, 13, MUTED, 20)
        peek = f"{_dates(s.choices[0])}. {confirmed(s)}" if s.choices else ""
    else:
        first = f'<h1 style="margin:0;font-size:24px;{big}">{_e(subject(alert))}</h1>'
        if alert.kind == "failure":
            first += _p(_e(UNKNOWN), top=8) + _p("What went wrong", 13, MUTED, 14)
            first += "".join(_p(_e(plain(x)), 13, MUTED) for x in alert.lines)
        else:
            first += "".join(map(_line, alert.lines))
    if alert.url:
        first += _button(alert.url, "Open this trip" if s else "Open FlightLens")
    off = " " + _link(f"{site}/settings", "Turn them off") if site else ""
    inside = f'{_header()}<div style="padding:22px 0 6px">{first}</div>{rest}{_p(_e(WHY) + off, 13, MUTED, 8 if s else 20)}'
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            f'<meta name="color-scheme" content="light"><title>{_e(subject(alert))}</title></head>'
            f'<body style="margin:0;background:{PANEL};{FONT}"><div style="display:none;max-height:0;overflow:hidden">{_e(peek)}</div>'
            + _table(f'<tr><td align="center" style="padding:16px 16px 28px;{FONT}">'
                     f'<div style="max-width:560px;margin:0 auto;text-align:left">{inside}</div></td></tr>', f"background:{PANEL}")
            + "</body></html>")
