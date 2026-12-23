"""Convert validated AI output into canonical, persistence-ready listings."""
from __future__ import annotations
import re
from tire_intel.domain.models import ExtractedListing, NormalizedListing, UNKNOWN
from tire_intel.normalization import normalize_availability, normalize_brand, normalize_condition, normalize_dimensions, normalize_text, parse_price

_INTEGER = re.compile(r"\d+")

def to_normalized_listing(extracted: ExtractedListing, original_text: str) -> NormalizedListing:
    parsed = parse_price(extracted.price_text, extracted.currency_hint)
    quantity_match = _INTEGER.search(extracted.quantity_text or "")
    quantity = int(quantity_match.group(0)) if quantity_match else None
    country = normalize_text(extracted.country) or UNKNOWN
    tire_type = normalize_text(extracted.tire_type) or UNKNOWN
    specs = dict(extracted.extra_specs)
    if country != UNKNOWN:
        specs["country"] = country
    if tire_type != UNKNOWN:
        specs["tire_type"] = tire_type
    return NormalizedListing(
        brand=normalize_brand(extracted.brand),
        model=normalize_text(extracted.model) or UNKNOWN,
        dimensions=normalize_dimensions(extracted.dimensions),
        tire_type=tire_type,
        country=country,
        condition=normalize_condition(original_text, extracted.condition.value if hasattr(extracted.condition, "value") else None),
        amount_minor=parsed.amount_minor if extracted.price_text else None,
        currency=parsed.currency,
        price_type=parsed.price_type if extracted.price_text else extracted.price_type,
        quantity=quantity,
        availability=normalize_availability(original_text, extracted.availability.value if hasattr(extracted.availability, "value") else None),
        specs=specs,
        seller=extracted.seller,
        confidence=extracted.confidence,
        evidence=dict(extracted.evidence),
    )
