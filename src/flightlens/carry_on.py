"""Carry-on eligibility of the fare a search engine shows (usually the carrier's lowest/basic fare).

No current provider reports this reliably, so it comes from config/carry_on.yaml, which the
user should keep verified. Unlisted carriers are UNKNOWN — never assumed included.
"""
from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from flightlens.airports import region
from flightlens.models import CarryOn, CashOffer

Region = Literal["NA", "SA", "EU", "AS", "AF", "OC"]
_ORDER = [CarryOn.INCLUDED, CarryOn.UNKNOWN, CarryOn.EXCLUDED]


class CarryOnRules(BaseModel):
    carriers: dict[str, CarryOn] = Field(default_factory=dict)
    included_to: dict[str, list[Region]] = Field(default_factory=dict)  # where a carrier's lowest fare does include one

    def for_carrier(self, code: str, *ends: str) -> CarryOn:
        """`ends` are the airports where one direction of travel starts and ends."""
        usual, far = self.carriers.get(code, CarryOn.UNKNOWN), self.included_to.get(code)
        if not far:
            return usual
        regions = [region(a) for a in ends]
        if any(r in far for r in regions):
            return CarryOn.INCLUDED
        return CarryOn.UNKNOWN if None in regions else usual  # an unknown airport may be far away

    def by_carrier(self, offer: CashOffer) -> dict[str, CarryOn]:
        """The worst case for each carrier. Each direction is judged on its own, because it can be its own ticket."""
        out: dict[str, CarryOn] = {}
        for it in offer.itineraries:
            for c in it.carriers:
                out[c] = max(out.get(c, CarryOn.INCLUDED), self.for_carrier(c, it.origin, it.destination), key=_ORDER.index)
        return out

    def for_offer(self, offer: CashOffer) -> CarryOn:
        """Worst case across the whole journey."""
        return max(self.by_carrier(offer).values(), key=_ORDER.index, default=CarryOn.UNKNOWN)

    @classmethod
    def load(cls, path: Path) -> CarryOnRules:
        listed = (yaml.safe_load(path.read_text()) or {}).get("carriers") or {}
        return cls(carriers={code: body["lowest_fare"] for code, body in listed.items()},
                   included_to={code: body["included_to"] for code, body in listed.items() if "included_to" in body})
