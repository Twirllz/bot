"""Validate and normalize LLM output before it reaches the database."""
from __future__ import annotations
import re
from typing import Any
from tire_intel.domain.enums import Availability, Condition, Currency, PriceType
from tire_intel.domain.models import ExtractedListing, ExtractedSeller, UNKNOWN
from tire_intel.normalization import detect_currency, detect_price_type, normalize_availability, normalize_brand, normalize_condition, normalize_dimensions, normalize_phone, normalize_text, parse_price
from .heuristic import HeuristicSignals

def _first(payload: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = payload.get(key)
        if value not in (None, "", [], {}):
            return value
    return None

def _text(value: Any) -> str | None:
    if value is None or isinstance(value, (dict, list)):
        return None
    text = str(value).strip()
    return text or None

def _enum(value: Any, enum_type: type, fallback: Any) -> Any:
    if value in (None, "", "Unknown", "unknown"):
        return fallback
    try:
        return enum_type(str(value).strip().lower())
    except ValueError:
        return fallback

def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    match = re.search(r"\d+", str(value or ""))
    return int(match.group(0)) if match else None

def to_extracted_listing(payload: dict[str, Any], original_text: str, signals: HeuristicSignals, *, confidence: float | None = None) -> ExtractedListing:
    notes: list[str] = []
    normalized_original = normalize_text(original_text)
    brand_value = _text(_first(payload, "brand", "brand_name", "make"))
    brand = normalize_brand(brand_value) if brand_value else UNKNOWN
    if brand == UNKNOWN and signals.brand != UNKNOWN:
        brand = signals.brand
        notes.append("brand filled by exact alias match")
    dimensions_value = _text(_first(payload, "dimensions", "size", "tire_size"))
    dimensions = normalize_dimensions(dimensions_value) if dimensions_value else UNKNOWN
    if dimensions == UNKNOWN and signals.dimensions != UNKNOWN:
        dimensions = signals.dimensions
        notes.append("dimensions filled by exact pattern match")
    condition_hint = _text(_first(payload, "condition"))
    condition = normalize_condition(original_text, condition_hint)
    availability_hint = _text(_first(payload, "availability"))
    availability = normalize_availability(original_text, availability_hint)
    price_text = _text(_first(payload, "price_text", "price", "price_raw"))
    if price_text and normalize_text(price_text) not in normalized_original:
        notes.append("price snippet not found verbatim in the message")
    if not price_text:
        notes.append("no price extracted")
    currency_hint = _text(_first(payload, "currency", "currency_hint"))
    currency = detect_currency(price_text or original_text, currency_hint)
    price_type = _enum(_first(payload, "price_type"), PriceType, detect_price_type(price_text or ""))
    quantity_text = _text(_first(payload, "quantity", "stock", "qty"))
    quantity = _int(quantity_text)
    if quantity_text and quantity is None:
        notes.append("quantity could not be parsed")
    raw_seller = _first(payload, "seller") or {}
    if not isinstance(raw_seller, dict):
        raw_seller = {}
    seller = ExtractedSeller(
        business_name=_text(raw_seller.get("business_name")) or UNKNOWN,
        telegram_username=(_text(raw_seller.get("telegram_username")) or "").lstrip("@") or None,
        telegram_id=_int(raw_seller.get("telegram_id")),
        phone=normalize_phone(_text(raw_seller.get("phone"))),
        whatsapp=normalize_phone(_text(raw_seller.get("whatsapp"))),
        location=_text(raw_seller.get("location")) or UNKNOWN,
        raw_contact=_text(raw_seller.get("raw_contact")),
    )
    extra_specs_raw = _first(payload, "extra_specs", "specs") or {}
    extra_specs = {str(k)[:64]: str(v)[:255] for k, v in extra_specs_raw.items() if isinstance(extra_specs_raw, dict) and v not in (None, "")} if isinstance(extra_specs_raw, dict) else {}
    evidence: dict[str, str] = {}
    raw_evidence = payload.get("evidence") or {}
    if isinstance(raw_evidence, dict):
        for field, snippet in raw_evidence.items():
            text_snippet = _text(snippet)
            if not text_snippet:
                continue
            if normalize_text(text_snippet) in normalized_original:
                evidence[str(field)[:64]] = text_snippet[:500]
            else:
                notes.append(f"evidence for {field} not found in original text")
    llm_confidence = _first(payload, "confidence")
    score = float(confidence if confidence is not None else (llm_confidence or 0.0))
    score = max(0.0, min(1.0, score))
    llm_price = parse_price(price_text).amount if price_text else None
    heuristic_price = signals.price.amount
    if llm_price and heuristic_price and llm_price != heuristic_price:
        difference = abs(llm_price - heuristic_price) / max(llm_price, heuristic_price)
        if difference > 0.01:
            score = max(0.0, score - 0.2)
            notes.append("AI price conflicts with deterministic parser")
    llm_related = bool(payload.get("is_tire_related", False))
    is_related = llm_related or signals.strong_tire_evidence
    if is_related and not llm_related:
        notes.append("relevance overridden by exact tire evidence")
    if notes:
        score = max(0.0, score - 0.05 * len(notes))
    return ExtractedListing(is_tire_related=is_related, brand=brand, model=_text(_first(payload, "model", "tire_model")) or UNKNOWN, dimensions=dimensions, tire_type=_text(_first(payload, "tire_type", "type")) or UNKNOWN, country=_text(_first(payload, "country", "origin")) or UNKNOWN, condition=condition, price_text=price_text, currency_hint=currency.value if currency is not Currency.UNKNOWN else None, price_type=price_type, quantity_text=quantity_text, availability=availability, extra_specs=extra_specs, seller=seller, confidence=round(score, 3), evidence=evidence, notes="; ".join(notes) or None)
