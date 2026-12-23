"""Tire-specific normalization: brands, dimensions, condition and identity."""
from __future__ import annotations
import re
from tire_intel.domain.enums import Availability, Condition
from .persian import normalize_text

BRAND_ALIASES: dict[str, tuple[str, ...]] = {
    "Michelin": ("michelin", "mishlen", "\u0645\u06cc\u0634\u0644\u0646"),
    "Bridgestone": ("bridgestone", "\u0628\u0631\u06cc\u062c\u0633\u062a\u0648\u0646"),
    "Continental": ("continental", "\u06a9\u0646\u062a\u06cc\u0646\u0646\u062a\u0627\u0644"),
    "Pirelli": ("pirelli", "\u067e\u06cc\u0631\u0644\u06cc"),
    "Goodyear": ("goodyear", "\u06af\u0648\u062f\u06cc\u0631"),
    "Dunlop": ("dunlop", "\u062f\u0627\u0646\u0644\u0648\u067e"),
    "Hankook": ("hankook", "\u0647\u0627\u0646\u06a9\u0648\u06a9"),
    "Yokohama": ("yokohama", "\u06cc\u0648\u06a9\u0648\u0647\u0627\u0645\u0627"),
    "Kumho": ("kumho", "\u06a9\u0648\u0645\u0647\u0648"),
    "Nexen": ("nexen", "\u0646\u06a9\u0633\u0646"),
    "Toyo": ("toyo", "\u062a\u0648\u06cc\u0648"),
    "Maxxis": ("maxxis", "\u0645\u0627\u06a9\u0633\u06cc\u0633"),
    "Linglong": ("linglong"),
    "Zeta": ("zeta"),
    "Barum": ("barum"),
    "Vredestein": ("vredestein"),
    "Sailun": ("sailun"),
    "Cooper": ("cooper"),
}
_ALIAS_TO_BRAND = {normalize_text(alias).casefold(): canonical for canonical, aliases in BRAND_ALIASES.items() for alias in (canonical, *aliases)}
_DIMENSION = re.compile(r"(?<!\d)(\d{3})\s*[/\-.\s\\]\s*(\d{2,3})\s*(?:R|r|\u0631)?\s*(\d{2})(?!\d)", re.IGNORECASE)
_COMPACT_DIMENSION = re.compile(r"(?<!\d)(1[4-9]|2[0-9]|3[0-5])(\d{2})(1[0-9]|2[0-4])(?!\d)")
# Patterns match normalized text (normalize_text maps آ->ا, ك->ک, etc.)
_NEW = re.compile(r"\bnew\b|\u0627\u06a9\u0628\u0646\u062f|\u0646\u0648\b|\u062c\u062f\u06cc\u062f", re.IGNORECASE)
_USED = re.compile(r"\bused\b|\u062f\u0633\u062a\s*\u062f\u0648\u0645|\u06a9\u0627\u0631\u06a9\u0631\u062f\u0647|\u0627\u0633\u062a\u0648\u06a9|second hand|pre[- ]owned", re.IGNORECASE)
_OUT_OF_STOCK = re.compile(r"\u0641\u0631\u0648\u062e\u062a\u0647\s*\u0634\u062f|\u0646\u0627\u0645\u0648\u062c\u0648\u062f|\u062a\u0645\u0627\u0645\s*\u0634\u062f|sold out|out of stock|none available", re.IGNORECASE)
_IN_STOCK = re.compile(r"\u0645\u0648\u062c\u0648\u062f|\u0627\u0645\u0627\u062f\u0647|available|in stock|ready", re.IGNORECASE)


def normalize_brand(value: str | None) -> str:
    if not value or not value.strip() or value.strip().casefold() == "unknown":
        return "Unknown"
    cleaned = normalize_text(value).strip()
    canonical = _ALIAS_TO_BRAND.get(cleaned.casefold())
    return canonical or cleaned


def parse_dimensions(text: str | None) -> str | None:
    if not text:
        return None
    normalized = normalize_text(text)
    for match in _DIMENSION.finditer(normalized):
        width, ratio, diameter = (int(part) for part in match.groups())
        if 145 <= width <= 355 and 20 <= ratio <= 90 and 10 <= diameter <= 24:
            return f"{width}/{ratio}R{diameter}"
    for match in _COMPACT_DIMENSION.finditer(normalized):
        width, ratio, diameter = (int(part) for part in match.groups())
        if 145 <= width <= 355 and 20 <= ratio <= 90 and 10 <= diameter <= 24:
            return f"{width}/{ratio}R{diameter}"
    return None


def normalize_dimensions(value: str | None) -> str:
    if not value or value.strip().casefold() == "unknown":
        return "Unknown"
    parsed = parse_dimensions(value) or parse_dimensions(normalize_text(value))
    return parsed or value.strip()


def normalize_condition(text: str | None, hint: str | None = None) -> Condition:
    source = normalize_text(text or "")
    if _USED.search(source):
        return Condition.USED
    if _NEW.search(source):
        return Condition.NEW
    hint_value = (hint or "").strip().lower()
    if hint_value in {Condition.NEW.value, "new"}:
        return Condition.NEW
    if hint_value in {Condition.USED.value, "used"}:
        return Condition.USED
    return Condition.UNKNOWN


def normalize_availability(text: str | None, hint: str | None = None) -> Availability:
    source = normalize_text(text or "")
    if _OUT_OF_STOCK.search(source):
        return Availability.OUT_OF_STOCK
    if _IN_STOCK.search(source):
        return Availability.IN_STOCK
    hint_value = (hint or "").strip().lower()
    if hint_value in {Availability.IN_STOCK.value, "available"}:
        return Availability.IN_STOCK
    if hint_value in {Availability.OUT_OF_STOCK.value, "sold"}:
        return Availability.OUT_OF_STOCK
    return Availability.UNKNOWN


def product_signature(listing: object) -> str:
    values = ("brand", "model", "dimensions", "tire_type", "country", "condition")
    parts: list[str] = []
    for name in values:
        value = getattr(listing, name, "Unknown")
        value = value.value if hasattr(value, "value") else value
        parts.append(normalize_text(str(value)).casefold() if value else "unknown")
    return "|".join(parts)
