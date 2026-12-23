"""Price analytics over normalized, spec-matched price records.

All comparisons are restricted to products with the same canonical signature
(brand/model/dimensions/type/country/condition) and the same currency. IRR and
TMN are *not* auto-converted because sellers use them ambiguously in practice.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tire_intel.db.schema import PriceRecord, Product, Seller


@dataclass(frozen=True)
class PricePoint:
    record_id: int
    product_id: int
    seller_id: int
    seller_name: str
    amount_minor: int
    currency: str
    price_type: str
    availability: str
    publication_date: datetime
    message_link: str | None


@dataclass(frozen=True)
class ProductPriceSummary:
    product_id: int
    signature: str
    currency: str
    latest: PricePoint | None
    cheapest: PricePoint | None
    average_minor: int | None
    min_minor: int | None
    max_minor: int | None
    sample_size: int


def _point(row: tuple) -> PricePoint:
    record, seller_name = row
    return PricePoint(
        record_id=record.id,
        product_id=record.product_id,
        seller_id=record.seller_id,
        seller_name=seller_name or "Unknown",
        amount_minor=record.amount_minor,
        currency=record.currency,
        price_type=record.price_type,
        availability=record.availability,
        publication_date=record.publication_date,
        message_link=record.message_link,
    )


def _priced_rows_query(session: Session, *, product_id: int | None = None, currency: str | None = None):
    stmt = (
        select(PriceRecord, Seller.business_name)
        .join(Seller, Seller.id == PriceRecord.seller_id)
        .where(PriceRecord.amount_minor.is_not(None))
        .where(PriceRecord.currency.notin_(["UNKNOWN", ""]))
    )
    if product_id is not None:
        stmt = stmt.where(PriceRecord.product_id == product_id)
    if currency:
        stmt = stmt.where(PriceRecord.currency == currency)
    return stmt


def latest_price(session: Session, product_id: int, currency: str) -> PricePoint | None:
    """Latest observed price for one product in one currency."""
    row = session.execute(
        _priced_rows_query(session, product_id=product_id, currency=currency)
        .order_by(PriceRecord.publication_date.desc(), PriceRecord.id.desc())
        .limit(1)
    ).first()
    return _point(row) if row else None


def cheapest_offers(
    session: Session, product_id: int, currency: str, *, limit: int = 10
) -> list[PricePoint]:
    """Cheapest current-ish offers for identical specs (same product+currency)."""
    rows = session.execute(
        _priced_rows_query(session, product_id=product_id, currency=currency)
        .order_by(PriceRecord.amount_minor.asc(), PriceRecord.publication_date.desc())
        .limit(limit)
    ).all()
    return [_point(row) for row in rows]


def price_history(
    session: Session,
    product_id: int,
    *,
    currency: str | None = None,
    seller_id: int | None = None,
    limit: int = 200,
) -> list[PricePoint]:
    """Append-only history for a product (optionally filtered)."""
    stmt = _priced_rows_query(session, product_id=product_id, currency=currency)
    if seller_id is not None:
        stmt = stmt.where(PriceRecord.seller_id == seller_id)
    rows = session.execute(
        stmt.order_by(PriceRecord.publication_date.desc(), PriceRecord.id.desc()).limit(limit)
    ).all()
    return [_point(row) for row in rows]


def market_summary(session: Session, product_id: int, currency: str) -> ProductPriceSummary:
    """Average/min/max for identical specs in a single currency."""
    product = session.get(Product, product_id)
    agg = session.execute(
        select(
            func.avg(PriceRecord.amount_minor),
            func.min(PriceRecord.amount_minor),
            func.max(PriceRecord.amount_minor),
            func.count(PriceRecord.id),
        ).where(
            PriceRecord.product_id == product_id,
            PriceRecord.currency == currency,
            PriceRecord.amount_minor.is_not(None),
        )
    ).one()
    avg, min_v, max_v, count = agg
    return ProductPriceSummary(
        product_id=product_id,
        signature=product.signature if product else "",
        currency=currency,
        latest=latest_price(session, product_id, currency),
        cheapest=(cheapest_offers(session, product_id, currency, limit=1) or [None])[0],
        average_minor=int(avg) if avg is not None else None,
        min_minor=int(min_v) if min_v is not None else None,
        max_minor=int(max_v) if max_v is not None else None,
        sample_size=int(count or 0),
    )


def detect_anomalies(
    session: Session,
    product_id: int,
    currency: str,
    *,
    low_factor: float = 0.7,
    high_factor: float = 1.3,
) -> list[dict]:
    """Flag prices far from the average for identical specs.

    The heuristic is intentionally simple and explainable; flagged rows should be
    reviewed by a human, not auto-rejected.
    """
    summary = market_summary(session, product_id, currency)
    if not summary.average_minor or summary.sample_size < 3:
        return []
    anomalies: list[dict] = []
    for point in price_history(session, product_id, currency=currency, limit=500):
        ratio = point.amount_minor / summary.average_minor
        if ratio <= low_factor or ratio >= high_factor:
            anomalies.append(
                {
                    "record_id": point.record_id,
                    "seller_id": point.seller_id,
                    "seller_name": point.seller_name,
                    "amount_minor": point.amount_minor,
                    "currency": point.currency,
                    "average_minor": summary.average_minor,
                    "ratio": round(ratio, 3),
                    "kind": "low" if ratio < 1 else "high",
                    "message_link": point.message_link,
                    "publication_date": point.publication_date.isoformat(),
                }
            )
    return anomalies


def compare_sellers(
    session: Session, product_id: int, currency: str
) -> list[dict]:
    """Latest price per seller for the same product/currency."""
    rows = session.execute(
        _priced_rows_query(session, product_id=product_id, currency=currency)
        .order_by(PriceRecord.seller_id.asc(), PriceRecord.publication_date.desc())
    ).all()
    latest_by_seller: dict[int, PricePoint] = {}
    for row in rows:
        point = _point(row)
        # Rows are newest-first per seller because of ordering? no - ordered by seller then date desc.
        if point.seller_id not in latest_by_seller:
            latest_by_seller[point.seller_id] = point
    return [
        {
            "seller_id": p.seller_id,
            "seller_name": p.seller_name,
            "amount_minor": p.amount_minor,
            "currency": p.currency,
            "publication_date": p.publication_date.isoformat(),
            "message_link": p.message_link,
            "price_type": p.price_type,
        }
        for p in sorted(latest_by_seller.values(), key=lambda x: x.amount_minor)
    ]


def products_missing_recent_offer(
    session: Session, *, stale_days: int = 7, now: datetime | None = None
) -> list[int]:
    """Products whose latest observed offer is older than ``stale_days``."""
    now = now or datetime.utcnow()
    cutoff = now - timedelta(days=stale_days)
    latest_dates = (
        select(
            PriceRecord.product_id.label("product_id"),
            func.max(PriceRecord.publication_date).label("last_seen"),
        )
        .group_by(PriceRecord.product_id)
        .subquery()
    )
    rows = session.execute(
        select(latest_dates.c.product_id).where(latest_dates.c.last_seen < cutoff)
    ).all()
    return [int(row[0]) for row in rows]
