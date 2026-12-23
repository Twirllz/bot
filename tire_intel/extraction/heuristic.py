"""Deterministic prefilter and offline extraction fallback."""
from __future__ import annotations
import re
from dataclasses import dataclass
from tire_intel.domain.enums import Availability, Condition, Currency, PriceType
from tire_intel.domain.models import ExtractedListing, ExtractedSeller, UNKNOWN
from tire_intel.normalization import ParsedPrice, find_phones, has_whatsapp, normalize_availability, normalize_condition, normalize_text, parse_dimensions, parse_price
from tire_intel.normalization.tires import BRAND_ALIASES

_TIRE_WORDS = re.compile(r"\u0644\u0627\u0633\u062a\u06cc\u06a9|\u062a\u0627\u06cc\u0631|tire|tyre|rubber", re.IGNORECASE)
_NOT_TIRE = re.compile(r"\u0644\u0627\u0633\u062a\u06cc\u06a9\s*\u06a9\u0641\u0634|\u06a9\u0641\u0634|\u06af\u0648\u0634\u06cc|\u0645\u0648\u0628\u0627\u06cc\u0644|laptop|shoe sole", re.IGNORECASE)
_USERNAME = re.compile(r"(?<![\w@])@([A-Za-z0-9_]{4,32})\b")
_QUANTITY = re.compile(r"(?<!\d)(\d{1,3})\s*(?:\u0639\u062f\u062f|\u062c\u0641\u062a|\u062d\u0644\u0642\u0647|pcs|pieces|tyres|tires)(?!\w)", re.IGNORECASE)
_TIRE_TYPE = re.compile(r"\u062a\u0627\u0628\u0633\u062a\u0627\u0646\u06cc|\u0632\u0645\u0633\u062a\u0627\u0646\u06cc|\u0686\u0647\u0627\u0631\s*\u0641\u0635\u0644|tubeless|radial|summer|winter|all[- ]season|sport", re.IGNORECASE)
_COUNTRY = re.compile(r"\u0633\u0627\u062e\u062a\s*([\u0600-\u06FFa-zA-Z ]{2,25})|made in\s+([A-Za-z ]{2,25})|\u0686\u06cc\u0646|\u0698\u0627\u067e\u0646|\u0627\u06cc\u062a\u0627\u0644\u06cc\u0627|\u0622\u0644\u0645\u0627\u0646|\u0641\u0631\u0627\u0646\u0633\u0647|\u06a9\u0631\u0647|\u062a\u0631\u06a9\u06cc\u0647|china|japan|italy|germany|korea|turkey", re.IGNORECASE)

@dataclass(frozen=True)
class HeuristicSignals:
    is_tire_related: bool
    brand: str
    dimensions: str
    price: ParsedPrice
    phones: tuple[str, ...]
    whatsapp: bool
    username: str | None
    quantity: int | None
    tire_type: str
    country: str
    condition: Condition
    availability: Availability

    @property
    def strong_tire_evidence(self) -> bool:
        return bool(self.brand != UNKNOWN or self.dimensions != UNKNOWN)


def detect_brand(text: str) -> str:
    normalized = normalize_text(text).casefold()
    for canonical, aliases in BRAND_ALIASES.items():
        for alias in aliases:
            if len(alias) < 3:
                continue
            if re.search(rf"(?<!\w){re.escape(alias.casefold())}(?!\w)", normalized):
                return canonical
    return UNKNOWN


def _first_line_containing(text: str, needle: str) -> str | None:
    if not needle:
        return None
    normalized_needle = normalize_text(needle).casefold()
    for line in text.splitlines():
        if normalized_needle and normalized_needle in normalize_text(line).casefold():
            return line.strip()[:300]
    return None


def heuristic_signals(text: str) -> HeuristicSignals:
    normalized = normalize_text(text)
    brand = detect_brand(normalized)
    dimensions = parse_dimensions(normalized) or UNKNOWN
    price = parse_price(text)
    phones = tuple(find_phones(text))
    username_match = _USERNAME.search(normalized)
    username = username_match.group(1) if username_match else None
    quantity_match = _QUANTITY.search(normalized)
    quantity = int(quantity_match.group(1)) if quantity_match else None
    type_match = _TIRE_TYPE.search(normalized)
    country_match = _COUNTRY.search(normalized)
    has_tire_word = bool(_TIRE_WORDS.search(normalized))
    unrelated = bool(_NOT_TIRE.search(normalized))
    is_tire_related = (brand != UNKNOWN or dimensions != UNKNOWN) or (has_tire_word and not unrelated)
    return HeuristicSignals(
        is_tire_related=is_tire_related,
        brand=brand,
        dimensions=dimensions,
        price=price,
        phones=phones,
        whatsapp=has_whatsapp(text),
        username=username,
        quantity=quantity,
        tire_type=type_match.group(0) if type_match else UNKNOWN,
        country=(country_match.group(0) if country_match else UNKNOWN),
        condition=normalize_condition(text),
        availability=normalize_availability(text),
    )


def heuristic_extract(text: str) -> ExtractedListing:
    signals = heuristic_signals(text)
    seller = ExtractedSeller(
        business_name=UNKNOWN,
        telegram_username=signals.username,
        phone=signals.phones[0] if signals.phones else None,
        whatsapp=signals.phones[0] if signals.whatsapp and signals.phones else None,
        location=UNKNOWN,
        raw_contact=" | ".join(part for part in (" ".join(signals.phones), f"@{signals.username}" if signals.username else None) if part) or None,
    )
    evidence: dict[str, str] = {}
    for field, needle in (("price", signals.price.raw), ("brand", signals.brand if signals.brand != UNKNOWN else None), ("dimensions", signals.dimensions if signals.dimensions != UNKNOWN else None)):
        snippet = _first_line_containing(text, needle or "")
        if snippet:
            evidence[field] = snippet
    return ExtractedListing(
        is_tire_related=signals.is_tire_related,
        brand=signals.brand,
        model=UNKNOWN,
        dimensions=signals.dimensions,
        tire_type=signals.tire_type,
        country=signals.country,
        condition=signals.condition,
        price_text=signals.price.token,
        currency_hint=signals.price.currency.value if signals.price.currency is not Currency.UNKNOWN else None,
        price_type=signals.price.price_type,
        quantity_text=str(signals.quantity) if signals.quantity else None,
        availability=signals.availability,
        extra_specs={},
        seller=seller,
        confidence=0.55 if signals.is_tire_related else 0.9,
        evidence=evidence,
        notes="heuristic extraction; review recommended",
    )
