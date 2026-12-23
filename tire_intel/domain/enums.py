"""Enumerations used across the tire intelligence subsystem."""

from enum import StrEnum


class ExtractionStatus(StrEnum):
    PENDING = "pending"
    PROCESSED = "processed"
    IRRELEVANT = "irrelevant"
    NEEDS_REVIEW = "needs_review"
    FAILED = "failed"


class PriceType(StrEnum):
    ACTUAL = "actual"
    PROMOTIONAL = "promotional"
    ESTIMATED = "estimated"
    UNKNOWN = "unknown"


class Availability(StrEnum):
    IN_STOCK = "in_stock"
    OUT_OF_STOCK = "out_of_stock"
    UNKNOWN = "unknown"


class Condition(StrEnum):
    NEW = "new"
    USED = "used"
    UNKNOWN = "unknown"


class Currency(StrEnum):
    IRR = "IRR"
    TMN = "TMN"
    USD = "USD"
    EUR = "EUR"
    UNKNOWN = "UNKNOWN"


class IdentifierKind(StrEnum):
    TELEGRAM_USERNAME = "telegram_username"
    TELEGRAM_ID = "telegram_id"
    PHONE = "phone"
    WHATSAPP = "whatsapp"
