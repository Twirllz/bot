"""SQLAlchemy ORM schema."""
from __future__ import annotations
from datetime import datetime
from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

class Base(DeclarativeBase):
    pass

class Channel(Base):
    __tablename__ = "tire_channels"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ref: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    title: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

class RawMessage(Base):
    __tablename__ = "tire_raw_messages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    channel_id: Mapped[int] = mapped_column(ForeignKey("tire_channels.id"), index=True)
    message_id: Mapped[int] = mapped_column(Integer)
    published_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    text: Mapped[str] = mapped_column(Text, default="")
    raw_json: Mapped[dict] = mapped_column(JSON, default=dict)
    url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(32), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    channel: Mapped[Channel] = relationship(lazy="joined")
    extractions: Mapped[list["ExtractionResult"]] = relationship(back_populates="message", cascade="all, delete-orphan")
    __table_args__ = (
        Index("ix_tire_message_status", "status", "published_at"),
        Index("ix_tire_message_hash", "channel_id", "content_hash"),
        Index("ix_tire_message_identity", "channel_id", "message_id", unique=True),
    )

class ExtractionResult(Base):
    __tablename__ = "tire_extraction_results"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    message_id: Mapped[int] = mapped_column(ForeignKey("tire_raw_messages.id"), index=True)
    is_tire_related: Mapped[bool] = mapped_column(Boolean, default=False)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    model: Mapped[str] = mapped_column(String(128), default="")
    prompt_version: Mapped[str] = mapped_column(String(64), default="")
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    normalized: Mapped[dict] = mapped_column(JSON, default=dict)
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(32), default="processed")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    message: Mapped[RawMessage] = relationship(back_populates="extractions")

class Product(Base):
    __tablename__ = "tire_products"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    signature: Mapped[str] = mapped_column(String(512), unique=True, index=True)
    brand: Mapped[str] = mapped_column(String(128), default="Unknown")
    model: Mapped[str] = mapped_column(String(255), default="Unknown")
    dimensions: Mapped[str] = mapped_column(String(64), default="Unknown")
    tire_type: Mapped[str] = mapped_column(String(128), default="Unknown")
    country: Mapped[str] = mapped_column(String(128), default="Unknown")
    condition: Mapped[str] = mapped_column(String(32), default="unknown")
    specs: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

class Seller(Base):
    __tablename__ = "tire_sellers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    business_name: Mapped[str] = mapped_column(String(255), default="Unknown")
    telegram_username: Mapped[str | None] = mapped_column(String(128), nullable=True)
    telegram_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    phone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    whatsapp: Mapped[str | None] = mapped_column(String(64), nullable=True)
    location: Mapped[str] = mapped_column(String(255), default="Unknown")
    source_channel: Mapped[str | None] = mapped_column(String(255), nullable=True)
    raw_contact: Mapped[str | None] = mapped_column(Text, nullable=True)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    identifiers: Mapped[list["SellerIdentifier"]] = relationship(back_populates="seller", cascade="all, delete-orphan")

class SellerIdentifier(Base):
    __tablename__ = "tire_seller_identifiers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    seller_id: Mapped[int] = mapped_column(ForeignKey("tire_sellers.id"), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    value: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    seller: Mapped[Seller] = relationship(back_populates="identifiers")
    __table_args__ = (Index("ix_tire_identifier_unique", "kind", "value", unique=True),)

class PriceRecord(Base):
    __tablename__ = "tire_price_records"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("tire_products.id"), index=True)
    seller_id: Mapped[int] = mapped_column(ForeignKey("tire_sellers.id"), index=True)
    message_id: Mapped[int] = mapped_column(ForeignKey("tire_raw_messages.id"), index=True)
    amount_minor: Mapped[int | None] = mapped_column(Integer, nullable=True)
    currency: Mapped[str] = mapped_column(String(16), default="UNKNOWN")
    price_type: Mapped[str] = mapped_column(String(32), default="unknown")
    availability: Mapped[str] = mapped_column(String(32), default="unknown")
    quantity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    publication_date: Mapped[datetime] = mapped_column(DateTime, index=True)
    message_link: Mapped[str | None] = mapped_column(String(512), nullable=True)
    specs_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    product: Mapped[Product] = relationship(lazy="joined")
    seller: Mapped[Seller] = relationship(lazy="joined")
    source_message: Mapped[RawMessage] = relationship(lazy="joined")
    __table_args__ = (
        Index("ix_tire_price_product_date", "product_id", "publication_date"),
        Index("ix_tire_price_seller_product", "seller_id", "product_id"),
        Index("ix_tire_price_source", "message_id", "product_id", "seller_id", unique=True),
    )

class Correction(Base):
    __tablename__ = "tire_corrections"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    entity_type: Mapped[str] = mapped_column(String(32), index=True)
    entity_id: Mapped[int] = mapped_column(Integer, index=True)
    field: Mapped[str] = mapped_column(String(64))
    old_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    new_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    corrected_by: Mapped[str] = mapped_column(String(128), default="manual")
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

class ReportRun(Base):
    __tablename__ = "tire_report_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    report_date: Mapped[str] = mapped_column(String(10), index=True)
    csv_path: Mapped[str] = mapped_column(String(512))
    xlsx_path: Mapped[str] = mapped_column(String(512))
    summary: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
