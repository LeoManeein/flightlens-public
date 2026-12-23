"""Carry-on eligibility of the fare a search engine shows (usually the carrier's lowest/basic fare).

No current provider reports this reliably, so it comes from config/carry_on.yaml, which the
user should keep verified. Unlisted carriers are UNKNOWN — never assumed included.
"""
from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from flightlens.models import CarryOn

_ORDER = [CarryOn.INCLUDED, CarryOn.UNKNOWN, CarryOn.EXCLUDED]


class CarryOnRules(BaseModel):
    carriers: dict[str, CarryOn] = Field(default_factory=dict)

    def for_carrier(self, code: str) -> CarryOn:
        return self.carriers.get(code, CarryOn.UNKNOWN)

    def for_carriers(self, codes: list[str]) -> CarryOn:
        """Worst case across all carriers on the journey."""
        return max((self.for_carrier(c) for c in codes), key=_ORDER.index, default=CarryOn.UNKNOWN)

    @classmethod
    def load(cls, path: Path) -> CarryOnRules:
        raw = yaml.safe_load(path.read_text()) or {}
        return cls(carriers={code: body["lowest_fare"] for code, body in (raw.get("carriers") or {}).items()})
