"""Data model shared by every step.

A Listing is one ad on one site, as read in one run. A field the ad does not
state is None, never a guessed default: outputs show it as "N/I".
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field, fields
from typing import Any
from urllib.parse import urlsplit

NOT_INFORMED = "N/I"
TO_CONFIRM = "To confirm"

# Monthly values for rentals; sale_price for purchases.
PRICE_FIELDS = ("rent", "sale_price", "condo_fee", "property_tax", "other_fees")
_FLOAT_FIELDS = PRICE_FIELDS + ("area_m2",)
_INT_FIELDS = ("bedrooms", "bathrooms", "parking_spaces")
_TEXT_FIELDS = (
    "title",
    "property_type",
    "street",
    "number",
    "neighborhood",
    "city",
    "description",
    "photo_url",
)


@dataclass(frozen=True)
class Listing:
    """One ad as published by one site."""

    source: str
    source_id: str
    url: str
    title: str | None = None
    property_type: str | None = None
    rent: float | None = None
    sale_price: float | None = None
    condo_fee: float | None = None
    property_tax: float | None = None  # per month
    other_fees: float | None = None  # per month: service fee, insurance...
    area_m2: float | None = None
    bedrooms: int | None = None
    bathrooms: int | None = None
    parking_spaces: int | None = None
    street: str | None = None
    number: str | None = None
    neighborhood: str | None = None  # as written in the ad, not the official one
    city: str | None = None
    lat: float | None = None
    lon: float | None = None
    description: str | None = None
    photo_url: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in ("source", "source_id", "url"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"Listing.{name} must be non-empty text")
        if ":" in self.source:
            raise ValueError("Listing.source must not contain ':'")
        parts = urlsplit(self.url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError(f"Listing.url must be an http(s) URL with a host, got {self.url!r}")
        for name in _TEXT_FIELDS:
            value = getattr(self, name)
            if value is not None and not isinstance(value, str):
                raise ValueError(f"Listing.{name} must be text or None")
        for name in _FLOAT_FIELDS:
            value = getattr(self, name)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"Listing.{name} must be a number or None")
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"Listing.{name} must be a finite number >= 0, got {value}")
        for name in _INT_FIELDS:
            value = getattr(self, name)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"Listing.{name} must be a whole number >= 0 or None")
        for name, low, high in (("lat", -90, 90), ("lon", -180, 180)):
            value = getattr(self, name)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"Listing.{name} must be a number or None")
            if not (math.isfinite(value) and low <= value <= high):
                raise ValueError(f"Listing.{name} out of range: {value}")
        if (self.lat is None) != (self.lon is None):
            raise ValueError("Listing.lat and Listing.lon must be given together")
        if not isinstance(self.extra, dict):
            raise ValueError("Listing.extra must be a mapping")
        try:
            json.dumps(self.extra, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Listing.extra must hold plain JSON values: {exc}") from None

    @property
    def key(self) -> str:
        """Stable identifier across runs: '<source>:<source_id>'."""
        return f"{self.source}:{self.source_id}"

    def prices(self) -> dict[str, float | None]:
        return {name: getattr(self, name) for name in PRICE_FIELDS}

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Listing:
        if not isinstance(data, dict):
            raise ValueError(f"a Listing must be read from a mapping, got {type(data).__name__}")
        known = {f.name for f in fields(cls)}
        unknown = set(data) - known
        if unknown:
            raise ValueError(f"unknown Listing fields: {', '.join(sorted(unknown))}")
        missing = [n for n in ("source", "source_id", "url") if n not in data]
        if missing:
            raise ValueError(f"missing Listing fields: {', '.join(missing)}")
        return cls(**data)


def display(value: Any) -> str:
    """Text for outputs: missing values are shown as N/I, never as zero or blank."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return NOT_INFORMED
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)
