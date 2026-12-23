"""Persistence operations used by the collector, ingestion and API layers."""
from __future__ import annotations
from hashlib import sha256
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session
from tire_intel.domain.enums import ExtractionStatus, IdentifierKind
from tire_intel.domain.models import CollectedMessage, ExtractedListing, ExtractedSeller, NormalizedListing, UNKNOWN
from tire_intel.normalization import normalize_phone, normalize_text, product_signature
from .schema import Channel, ExtractionResult, PriceRecord, Product, RawMessage, Seller, SellerIdentifier

def get_or_create_channel(session: Session, ref: str, title: str | None = None) -> Channel:
    ref = str(ref).lstrip("@").strip()
    channel = session.scalar(select(Channel).where(Channel.ref == ref))
    if channel is None:
        channel = Channel(ref=ref, title=title)
        session.add(channel)
        session.flush()
    elif title and not channel.title:
        channel.title = title
    return channel

def register_message(session: Session, message: CollectedMessage) -> RawMessage | None:
    channel = get_or_create_channel(session, message.channel)
    existing = session.scalar(select(RawMessage).where(RawMessage.channel_id == channel.id, RawMessage.message_id == message.message_id))
    if existing is not None:
        return None
    content_hash = sha256(normalize_text(message.text).encode("utf-8")).hexdigest()
    same_content = session.scalar(select(RawMessage).where(RawMessage.channel_id == channel.id, RawMessage.content_hash == content_hash))
    if same_content is not None:
        return None
    row = RawMessage(channel_id=channel.id, message_id=message.message_id, published_at=message.date, text=message.text, raw_json=message.raw, url=message.url, content_hash=content_hash, status=ExtractionStatus.PENDING.value)
    session.add(row)
    session.flush()
    return row

def latest_message_id(session: Session, channel_ref: str) -> int | None:
    channel = session.scalar(select(Channel).where(Channel.ref == channel_ref.lstrip("@")))
    if channel is None:
        return None
    return session.scalar(select(RawMessage.message_id).where(RawMessage.channel_id == channel.id).order_by(RawMessage.message_id.desc()).limit(1))

def list_pending_messages(session: Session, limit: int = 50) -> list[RawMessage]:
    statement = select(RawMessage).where(or_(RawMessage.status == ExtractionStatus.PENDING.value, RawMessage.status == ExtractionStatus.FAILED.value)).order_by(RawMessage.published_at.asc()).limit(limit)
    return list(session.scalars(statement))

def mark_message(session: Session, message: RawMessage, status: ExtractionStatus, error: str | None = None) -> None:
    from datetime import datetime
    message.status = status.value
    message.attempts += 1
    message.last_error = error[:2000] if error else None
    if status in {ExtractionStatus.PROCESSED, ExtractionStatus.IRRELEVANT, ExtractionStatus.NEEDS_REVIEW}:
        message.processed_at = datetime.utcnow()

def save_extraction(session: Session, message: RawMessage, extracted: ExtractedListing, *, status: ExtractionStatus, model: str, prompt_version: str, normalized: dict | None = None) -> ExtractionResult:
    existing = session.scalar(select(ExtractionResult).where(ExtractionResult.message_id == message.id, ExtractionResult.model == model, ExtractionResult.prompt_version == prompt_version))
    result = existing or ExtractionResult(message_id=message.id, model=model, prompt_version=prompt_version)
    result.payload = extracted.model_dump(mode="json")
    result.normalized = normalized or extracted.model_dump(mode="json")
    result.evidence = extracted.evidence
    result.is_tire_related = extracted.is_tire_related
    result.confidence = extracted.confidence
    result.status = status.value
    if existing is None:
        session.add(result)
    session.flush()
    return result

def upsert_product(session: Session, listing: NormalizedListing) -> Product:
    signature = product_signature(listing)
    product = session.scalar(select(Product).where(Product.signature == signature))
    if product is None:
        product = Product(signature=signature, brand=listing.brand, model=listing.model, dimensions=listing.dimensions, tire_type=listing.tire_type, country=listing.country, condition=listing.condition.value if hasattr(listing.condition, "value") else str(listing.condition), specs=dict(listing.specs))
        session.add(product)
        session.flush()
        return product
    merged = dict(product.specs or {})
    merged.update(listing.specs)
    product.specs = merged
    session.flush()
    return product

def _seller_candidates(seller: ExtractedSeller) -> list[tuple[str, str]]:
    candidates: list[tuple[str, str]] = []
    username = (seller.telegram_username or "").lstrip("@").strip().lower()
    if username:
        candidates.append((IdentifierKind.TELEGRAM_USERNAME.value, username))
    if seller.telegram_id:
        candidates.append((IdentifierKind.TELEGRAM_ID.value, str(seller.telegram_id)))
    for kind, value in ((IdentifierKind.PHONE, seller.phone), (IdentifierKind.WHATSAPP, seller.whatsapp)):
        normalized = normalize_phone(value)
        if normalized:
            candidates.append((kind.value, normalized))
    return list(dict.fromkeys(candidates))

def resolve_seller(session: Session, seller: ExtractedSeller, channel_ref: str, confidence: float = 0.0) -> Seller:
    candidates = _seller_candidates(seller)
    matched_ids: set[int] = set()
    matched_rows: list[SellerIdentifier] = []
    if candidates:
        conditions = [and_(SellerIdentifier.kind == kind, SellerIdentifier.value == value) for kind, value in candidates]
        matched_rows = list(session.scalars(select(SellerIdentifier).where(or_(*conditions))))
        matched_ids = {row.seller_id for row in matched_rows}
    if len(matched_ids) == 1:
        profile = session.get(Seller, next(iter(matched_ids)))
        existing_kinds = {(row.kind, row.value) for row in matched_rows}
        for kind, value in candidates:
            if (kind, value) not in existing_kinds:
                session.add(SellerIdentifier(seller_id=profile.id, kind=kind, value=value))
    else:
        profile = Seller(business_name=seller.business_name or UNKNOWN, telegram_username=seller.telegram_username or None, telegram_id=seller.telegram_id, phone=normalize_phone(seller.phone), whatsapp=normalize_phone(seller.whatsapp), location=seller.location or UNKNOWN, source_channel=channel_ref, raw_contact=seller.raw_contact, confidence=confidence)
        session.add(profile)
        session.flush()
        if len(matched_ids) <= 1:
            for kind, value in candidates:
                session.add(SellerIdentifier(seller_id=profile.id, kind=kind, value=value))
    _fill_missing(profile, business_name=seller.business_name, telegram_username=seller.telegram_username, telegram_id=seller.telegram_id, phone=normalize_phone(seller.phone), whatsapp=normalize_phone(seller.whatsapp), location=seller.location, raw_contact=seller.raw_contact)
    if confidence and confidence > profile.confidence:
        profile.confidence = confidence
    session.flush()
    return profile

def _fill_missing(profile: Seller, **values: object) -> None:
    for field, value in values.items():
        if value in (None, "", UNKNOWN, "unknown"):
            continue
        current = getattr(profile, field)
        if current in (None, "", UNKNOWN, "unknown"):
            setattr(profile, field, value)

def add_price_record(session: Session, listing: NormalizedListing, product: Product, seller: Seller, message: RawMessage) -> PriceRecord | None:
    existing = session.scalar(select(PriceRecord).where(PriceRecord.message_id == message.id, PriceRecord.product_id == product.id, PriceRecord.seller_id == seller.id))
    if existing is not None:
        return None
    record = PriceRecord(product_id=product.id, seller_id=seller.id, message_id=message.id, amount_minor=listing.amount_minor, currency=listing.currency.value if hasattr(listing.currency, "value") else str(listing.currency), price_type=listing.price_type.value if hasattr(listing.price_type, "value") else str(listing.price_type), availability=listing.availability.value if hasattr(listing.availability, "value") else str(listing.availability), quantity=listing.quantity, publication_date=message.published_at, message_link=message.url, specs_snapshot=dict(listing.specs), evidence=dict(listing.evidence))
    session.add(record)
    session.flush()
    return record
