"""Persian/Arabic text and digit normalization helpers."""
from __future__ import annotations
import re, unicodedata

_PERSIAN_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
_CHAR_MAP = str.maketrans({
    "ي": "ی", "ك": "ک", "ة": "ه", "أ": "ا", "إ": "ا", "آ": "ا", "ؤ": "و", "ئ": "ی", "ٱ": "ا",
    "ـ": "", "\u200c": "", "\u200d": "", "\ufeff": "", "٬": ",", "،": ",", "٫": ".", "؛": ";", "٪": "%", "؟": "?", "٤": "4",
})
_WHITESPACE = re.compile(r"\s+", re.UNICODE)

def to_ascii_digits(text: str) -> str:
    return text.translate(_PERSIAN_DIGITS).translate(_ARABIC_DIGITS)

def normalize_text(text: str | None) -> str:
    if not text:
        return ""
    normalized = unicodedata.normalize("NFKC", text)
    normalized = to_ascii_digits(normalized)
    normalized = normalized.translate(_CHAR_MAP)
    return _WHITESPACE.sub(" ", normalized).strip()
