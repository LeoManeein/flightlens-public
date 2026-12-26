"""The price history in an alert email, as a picture that travels inside the email. Gmail shows neither SVG nor scripts, and a
picture on a server would tell it when the email was opened. The same drawing as web/components/price-history.tsx, in the app's
font (email_assets/, from web/app/fonts) and with larger text, because an email's picture shrinks on a phone."""
from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from flightlens.alerts import Past, money

ASSETS = Path(__file__).with_name("email_assets")
W, H, L, R = 420, 200, 56, 14
WIDE, FINE = 1080, 2                      # drawn larger than shown, then scaled down for smooth lines
INK, MUTED, ACCENT, PAPER = "#161616", "#5c5c59", "#ff5c1a", "#fbfbf9"


def day(p: Past) -> str:
    return f"{p.on:%b} {p.on.day}"


def words(history: list[Past]) -> str:
    return ", ".join(f"{day(p)}: {money(p.price)}" for p in history)


def trend(history: list[Past]) -> str:
    """The app's sentence above its chart. In the past tense, because an email is read later."""
    first, last = history[0], history[-1]
    a, b = round(first.price), round(last.price)
    if a == b:
        return f"The price was back at {money(b)} on {day(last)}, the same as on {day(first)}."
    return f"The price {'fell' if b < a else 'rose'} from {money(a)} to {money(b)} between {day(first)} and {day(last)}."


def draw(history: list[Past], target: float | None = None) -> bytes:
    """A line through every day that has a price, spaced by date."""
    k = WIDE * FINE / W
    image = Image.new("RGB", (WIDE * FINE, round(H * k)), PAPER)
    d, prices = ImageDraw.Draw(image), [p.price for p in history]
    low, high = min(prices), max(prices)
    near = target is not None and low * .6 < target < high * 1.6
    ends = [low, high, *([target] if near else [])]
    pad = max(8, (max(ends) - min(ends)) * .12)
    lo, hi, days = min(ends) - pad, max(ends) + pad, max((history[-1].on - history[0].on).days, 1)

    def x(p: Past) -> float:
        return L + (W - L - R) * (p.on - history[0].on).days / days

    def y(price: float) -> float:
        return 12 + (hi - price) / (hi - lo) * (H - 48)

    def write(at: tuple[float, float], text: str, color: str, anchor: str, edge: int = 0) -> None:
        font = ImageFont.truetype(ASSETS / "geist-latin.ttf", round(14 * k))
        font.set_variation_by_axes([400])
        d.text((at[0] * k, at[1] * k), text, font=font, fill=color, anchor=anchor, stroke_width=round(edge * k), stroke_fill=PAPER)

    if near:
        for left in range(L, W - R, 8):
            d.line([(left * k, y(target) * k), (min(left + 4, W - R) * k, y(target) * k)], fill=MUTED, width=round(k))
    points, half = [(x(p) * k, y(p.price) * k) for p in history], 1.2 * k
    d.line(points, fill=INK, width=round(2 * half), joint="curve")
    for px, py in (points[0], points[-1]):
        d.ellipse([px - half, py - half, px + half, py + half], fill=INK)
    if near:
        write((L, y(target) + 5), f"Your target, {money(target)}", MUTED, "la", edge=2)
    (px, py), r = points[-1], 5 * k
    d.ellipse([px - r, py - r, px + r, py + r], fill=ACCENT)
    write((0, y(high)), money(high), MUTED, "lm")
    if y(low) - y(high) > 16:
        write((0, y(low)), money(low), INK, "lm")
    write((L, H - 3), day(history[0]), MUTED, "ls")
    write((W - R, H - 3), day(history[-1]), MUTED, "rs")
    out = io.BytesIO()
    image.resize((WIDE, round(H * WIDE / W)), Image.Resampling.LANCZOS).quantize(64).save(out, "PNG", optimize=True)
    return out.getvalue()
