"""Price parsing and normalization."""
from __future__ import annotations
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from tire_intel.domain.enums import Currency, PriceType
from .persian import normalize_text

_DIMENSION = re.compile(r"(?<!\d)\d{3}\s*[/\-.\s\\]\s*\d{2,3}\s*(?:R|r)?\s*\d{2}(?!\d)", re.IGNORECASE)
_PHONE = re.compile(r"\+?\d[\d\s\-()]{7,17}\d")
_NUMBER = re.compile(r"(?<![\d/.,])(\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)(?![\d/])")
_MULTIPLIERS = (
    (re.compile(r"(?:\u0645\u06cc\u0644\u06cc\u0648\u0646|million|\bmln\b|\bm\b)", re.IGNORECASE), Decimal(1_000_000)),
    (re.compile(r"(?:\u0647\u0632\u0627\u0631|thousand|\bk\b)", re.IGNORECASE), Decimal(1_000)),
)
_PROMOTIONAL = re.compile(r"\u0642\u06cc\u0645\u062a\s*\u0648\u06cc\u0698\u0647|\u062a\u062e\u0641\u06cc\u0641|\u062d\u0631\u0627\u062c|promo|special price|sale|discount", re.IGNORECASE)
_ESTIMATED = re.compile(r"\u062a\u0642\u0631\u06cc\u0628\u06cc|\u062a\u062e\u0645\u06cc\u0646\u06cc|\u062d\u062f\u0648\u062f|approximately|approx|around|roughly|~", re.IGNORECASE)
_CURRENCY_PATTERNS = (
    (Currency.TMN, re.compile(r"\u062a\u0648\u0645\u0627\u0646|\u062a\u0648\u0645\u0646|toman|tmn|\bt\b", re.IGNORECASE)),
    (Currency.IRR, re.compile(r"\u0631\u06cc\u0627\u0644|rial|irr", re.IGNORECASE)),
    (Currency.USD, re.compile(r"\u062f\u0644\u0627\u0631|\$|usd|dollar", re.IGNORECASE)),
    (Currency.EUR, re.compile(r"\u06cc\u0648\u0631\u0648|eur|euro|€", re.IGNORECASE)),
)

@dataclass(frozen=True)
class ParsedPrice:
    amount: Decimal | None
    currency: Currency
    price_type: PriceType
    raw: str | None
    token: str | None = None

    @property
    def amount_minor(self) -> int | None:
        if self.amount is None:
            return None
        return int((self.amount * 100).to_integral_value())


def detect_currency(text: str, hint: str | None = None) -> Currency:
    for source in (hint or "", text):
        normalized = normalize_text(source)
        for currency, pattern in _CURRENCY_PATTERNS:
            if pattern.search(normalized):
                return currency
    return Currency.UNKNOWN


def detect_price_type(text: str) -> PriceType:
    normalized = normalize_text(text)
    if _PROMOTIONAL.search(normalized):
        return PriceType.PROMOTIONAL
    if _ESTIMATED.search(normalized):
        return PriceType.ESTIMATED
    return PriceType.ACTUAL


def parse_price(text: str | None, hint: str | None = None) -> ParsedPrice:
    if not text and not hint:
        return ParsedPrice(None, detect_currency("", hint), PriceType.UNKNOWN, None)
    normalized = normalize_text(text or "")
    scrubbed = _DIMENSION.sub(" ", normalized)
    scrubbed = _PHONE.sub(" ", scrubbed)
    scrubbed = re.sub(r"(?<!\d)(?:19|20)\d{2}[/.\-]\d{1,2}[/.\-]\d{1,2}(?!\d)", " ", scrubbed)
    candidates: list[tuple[Decimal, str]] = []
    for match in _NUMBER.finditer(scrubbed):
        token = match.group(1)
        try:
            value = Decimal(token.replace(",", ""))
        except InvalidOperation:
            continue
        tail = scrubbed[match.end() : match.end() + 18]
        for pattern, factor in _MULTIPLIERS:
            if pattern.search(tail):
                value *= factor
                break
        if value > 0:
            candidates.append((value, token))
    if not candidates:
        return ParsedPrice(None, detect_currency(normalized, hint), PriceType.UNKNOWN, None)
    amount, token = max(candidates, key=lambda item: item[0])
    return ParsedPrice(
        amount=amount,
        currency=detect_currency(normalized, hint),
        price_type=detect_price_type(normalized),
        raw=text.strip() if text else None,
        token=token,
    )
