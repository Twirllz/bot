"""Phone/WhatsApp normalization."""
from __future__ import annotations
import re
from .persian import normalize_text

_SEPARATORS = re.compile(r"[\s\-().]+")
_PHONE_CANDIDATE = re.compile(r"\+?\d[\d\s\-().]{7,17}\d")
_WHATSAPP = re.compile(r"whats\s?app|whatsapp|\bwp\b", re.IGNORECASE)

def normalize_phone(value: str | None, default_code: str = "98") -> str | None:
    if not value:
        return None
    normalized = normalize_text(value)
    has_plus = normalized.strip().startswith("+") or normalized.strip().startswith("00")
    if has_plus:
        normalized = re.sub(r"^00", "+", normalized).lstrip("+")
    digits = _SEPARATORS.sub("", normalized)
    if not digits.isdigit():
        match = re.search(r"\d{8,15}", digits)
        if not match:
            return None
        digits = match.group(0)
    if has_plus:
        candidate = digits
    elif digits.startswith("00"):
        candidate = digits[2:]
    elif digits.startswith(default_code) and len(digits) >= 11:
        candidate = digits
    elif digits.startswith("0") and len(digits) >= 10:
        candidate = default_code + digits[1:]
    else:
        candidate = digits
    if not 9 <= len(candidate) <= 15:
        return None
    return "+" + candidate

def find_phones(text: str | None, default_code: str = "98") -> list[str]:
    if not text:
        return []
    normalized = normalize_text(text)
    found: list[str] = []
    for match in _PHONE_CANDIDATE.finditer(normalized):
        phone = normalize_phone(match.group(0), default_code=default_code)
        if phone and phone not in found:
            found.append(phone)
    return found

def has_whatsapp(text: str | None) -> bool:
    return bool(text and _WHATSAPP.search(normalize_text(text)))
