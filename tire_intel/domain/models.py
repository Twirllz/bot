"""Pydantic models that form the contract between subsystems."""

from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from .enums import Availability, Condition, Currency, PriceType

UNKNOWN = "Unknown"


class CollectedMessage(BaseModel):
    channel: str
    message_id: int
    date: datetime
    text: str = ""
    url: str | None = None
    sender_username: str | None = None
    sender_id: int | None = None
    raw: dict[str, Any] = Field(default_factory=dict)

    @field_validator("date")
    @classmethod
    def _ensure_datetime(cls, value: datetime) -> datetime:
        if value.tzinfo is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value


class ExtractedSeller(BaseModel):
    business_name: str = UNKNOWN
    telegram_username: str | None = None
    telegram_id: int | None = None
    phone: str | None = None
    whatsapp: str | None = None
    location: str = UNKNOWN
    raw_contact: str | None = None


class ExtractedListing(BaseModel):
    is_tire_related: bool = False
    brand: str = UNKNOWN
    model: str = UNKNOWN
    dimensions: str = UNKNOWN
    tire_type: str = UNKNOWN
    country: str = UNKNOWN
    condition: Condition = Condition.UNKNOWN
    price_text: str | None = None
    currency_hint: str | None = None
    price_type: PriceType = PriceType.UNKNOWN
    quantity_text: str | None = None
    availability: Availability = Availability.UNKNOWN
    extra_specs: dict[str, str] = Field(default_factory=dict)
    seller: ExtractedSeller = Field(default_factory=ExtractedSeller)
    confidence: float = 0.0
    evidence: dict[str, str] = Field(default_factory=dict)
    notes: str | None = None

    @model_validator(mode="after")
    def _check_confidence(self) -> "ExtractedListing":
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError("confidence must be between 0 and 1")
        return self

    @field_validator("brand", "model", "dimensions", "tire_type", "country", mode="before")
    @classmethod
    def _blank_to_unknown(cls, value: Any) -> str:
        if value is None or (isinstance(value, str) and not value.strip()):
            return UNKNOWN
        return str(value).strip()


class NormalizedListing(BaseModel):
    brand: str = UNKNOWN
    model: str = UNKNOWN
    dimensions: str = UNKNOWN
    tire_type: str = UNKNOWN
    country: str = UNKNOWN
    condition: Condition = Condition.UNKNOWN
    amount_minor: int | None = None
    currency: Currency = Currency.UNKNOWN
    price_type: PriceType = PriceType.UNKNOWN
    quantity: int | None = None
    availability: Availability = Availability.UNKNOWN
    specs: dict[str, str] = Field(default_factory=dict)
    seller: ExtractedSeller = Field(default_factory=ExtractedSeller)
    confidence: float = 0.0
    evidence: dict[str, str] = Field(default_factory=dict)

    @property
    def has_price(self) -> bool:
        return self.amount_minor is not None and self.currency is not Currency.UNKNOWN
