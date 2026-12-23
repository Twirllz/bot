"""FastAPI API for search, analytics and manual corrections."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import desc, distinct, func, select

from tire_intel.config import get_settings
from tire_intel.db.engine import get_session_factory, init_db
from tire_intel.db.schema import PriceRecord, Product, Seller
from tire_intel.services.corrections import apply_correction
from tire_intel.services.price_intelligence import (
    cheapest_offers,
    compare_sellers,
    detect_anomalies,
    latest_price,
    market_summary,
    price_history,
)
from tire_intel.services.reports import build_daily_report, generate_and_store_report


class CorrectionRequest(BaseModel):
    entity_type: str = Field(examples=["product", "seller", "price_record"])
    entity_id: int
    field: str
    new_value: str | int | None = None
    corrected_by: str = "manual"
    note: str | None = None


def _serialize_product(product: Product) -> dict[str, Any]:
    return {
        "id": product.id,
        "brand": product.brand,
        "model": product.model,
        "dimensions": product.dimensions,
        "tire_type": product.tire_type,
        "country": product.country,
        "condition": product.condition,
        "specs": product.specs,
        "created_at": product.created_at.isoformat() if product.created_at else None,
    }


def _serialize_seller(seller: Seller) -> dict[str, Any]:
    return {
        "id": seller.id,
        "business_name": seller.business_name,
        "telegram_username": seller.telegram_username,
        "telegram_id": seller.telegram_id,
        "phone": seller.phone,
        "whatsapp": seller.whatsapp,
        "location": seller.location,
        "source_channel": seller.source_channel,
        "raw_contact": seller.raw_contact,
    }


def _price_point_dict(point: Any) -> dict[str, Any] | None:
    if point is None:
        return None
    return {
        "record_id": point.record_id,
        "product_id": point.product_id,
        "seller_id": point.seller_id,
        "seller_name": point.seller_name,
        "amount_minor": point.amount_minor,
        "currency": point.currency,
        "price_type": point.price_type,
        "availability": point.availability,
        "publication_date": point.publication_date.isoformat(),
        "message_link": point.message_link,
    }


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="Tire Price Intelligence API", version="0.1.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.on_event("startup")
    def _startup() -> None:
        init_db()

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/brands")
    def brands() -> list[str]:
        with get_session_factory()() as session:
            rows = session.scalars(
                select(distinct(Product.brand)).where(Product.brand != "Unknown").order_by(Product.brand)
            ).all()
            return list(rows)

    @app.get("/products")
    def list_products(
        brand: str | None = None,
        model: str | None = None,
        dimensions: str | None = None,
        condition: str | None = None,
        tire_type: str | None = None,
        country: str | None = None,
        q: str | None = None,
        limit: int = Query(100, ge=1, le=500),
        offset: int = Query(0, ge=0),
    ) -> list[dict[str, Any]]:
        with get_session_factory()() as session:
            stmt = select(Product)
            if brand:
                stmt = stmt.where(func.lower(Product.brand) == brand.lower())
            if model:
                stmt = stmt.where(Product.model.ilike(f"%{model}%"))
            if dimensions:
                stmt = stmt.where(Product.dimensions == dimensions)
            if condition:
                stmt = stmt.where(Product.condition == condition)
            if tire_type:
                stmt = stmt.where(Product.tire_type.ilike(f"%{tire_type}%"))
            if country:
                stmt = stmt.where(Product.country.ilike(f"%{country}%"))
            if q:
                like = f"%{q}%"
                stmt = stmt.where(
                    Product.brand.ilike(like)
                    | Product.model.ilike(like)
                    | Product.dimensions.ilike(like)
                )
            stmt = stmt.order_by(Product.brand, Product.model).offset(offset).limit(limit)
            return [_serialize_product(p) for p in session.scalars(stmt)]

    @app.get("/products/{product_id}")
    def get_product(product_id: int) -> dict[str, Any]:
        with get_session_factory()() as session:
            product = session.get(Product, product_id)
            if product is None:
                raise HTTPException(status_code=404, detail="Product not found")
            return _serialize_product(product)

    @app.get("/products/{product_id}/history")
    def get_history(
        product_id: int,
        currency: str | None = None,
        seller_id: int | None = None,
        limit: int = Query(200, ge=1, le=1000),
    ) -> list[dict[str, Any]]:
        with get_session_factory()() as session:
            return [
                _price_point_dict(point)
                for point in price_history(
                    session, product_id, currency=currency, seller_id=seller_id, limit=limit
                )
            ]

    @app.get("/products/{product_id}/summary")
    def get_summary(product_id: int, currency: str = Query(...)) -> dict[str, Any]:
        with get_session_factory()() as session:
            summary = market_summary(session, product_id, currency)
            return {
                "product_id": summary.product_id,
                "signature": summary.signature,
                "currency": summary.currency,
                "latest": _price_point_dict(summary.latest),
                "cheapest": _price_point_dict(summary.cheapest),
                "average_minor": summary.average_minor,
                "min_minor": summary.min_minor,
                "max_minor": summary.max_minor,
                "sample_size": summary.sample_size,
            }

    @app.get("/products/{product_id}/cheapest")
    def get_cheapest(
        product_id: int, currency: str = Query(...), limit: int = Query(10, ge=1, le=100)
    ) -> list[dict[str, Any]]:
        with get_session_factory()() as session:
            return [_price_point_dict(p) for p in cheapest_offers(session, product_id, currency, limit=limit)]

    @app.get("/products/{product_id}/compare")
    def compare(product_id: int, currency: str = Query(...)) -> list[dict[str, Any]]:
        with get_session_factory()() as session:
            return compare_sellers(session, product_id, currency)

    @app.get("/products/{product_id}/anomalies")
    def anomalies(product_id: int, currency: str = Query(...)) -> list[dict[str, Any]]:
        with get_session_factory()() as session:
            return detect_anomalies(session, product_id, currency)

    @app.get("/sellers")
    def list_sellers(
        q: str | None = None,
        city: str | None = None,
        limit: int = Query(100, ge=1, le=500),
        offset: int = Query(0, ge=0),
    ) -> list[dict[str, Any]]:
        with get_session_factory()() as session:
            stmt = select(Seller)
            if city:
                stmt = stmt.where(Seller.location.ilike(f"%{city}%"))
            if q:
                like = f"%{q}%"
                stmt = stmt.where(
                    Seller.business_name.ilike(like)
                    | Seller.telegram_username.ilike(like)
                    | Seller.phone.ilike(like)
                )
            stmt = stmt.order_by(desc(Seller.updated_at)).offset(offset).limit(limit)
            return [_serialize_seller(s) for s in session.scalars(stmt)]

    @app.get("/offers")
    def list_offers(
        brand: str | None = None,
        model: str | None = None,
        dimensions: str | None = None,
        city: str | None = None,
        seller: str | None = None,
        min_price: int | None = Query(None, description="Minimum amount in minor units"),
        max_price: int | None = Query(None, description="Maximum amount in minor units"),
        currency: str | None = None,
        availability: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        limit: int = Query(100, ge=1, le=500),
        offset: int = Query(0, ge=0),
    ) -> list[dict[str, Any]]:
        """Search price records with product/seller filters."""
        with get_session_factory()() as session:
            stmt = (
                select(PriceRecord, Product, Seller)
                .join(Product, Product.id == PriceRecord.product_id)
                .join(Seller, Seller.id == PriceRecord.seller_id)
            )
            if brand:
                stmt = stmt.where(func.lower(Product.brand) == brand.lower())
            if model:
                stmt = stmt.where(Product.model.ilike(f"%{model}%"))
            if dimensions:
                stmt = stmt.where(Product.dimensions == dimensions)
            if city:
                stmt = stmt.where(Seller.location.ilike(f"%{city}%"))
            if seller:
                like = f"%{seller}%"
                stmt = stmt.where(
                    Seller.business_name.ilike(like) | Seller.telegram_username.ilike(like)
                )
            if min_price is not None:
                stmt = stmt.where(PriceRecord.amount_minor >= min_price)
            if max_price is not None:
                stmt = stmt.where(PriceRecord.amount_minor <= max_price)
            if currency:
                stmt = stmt.where(PriceRecord.currency == currency)
            if availability:
                stmt = stmt.where(PriceRecord.availability == availability)
            if date_from:
                stmt = stmt.where(PriceRecord.publication_date >= datetime.fromisoformat(date_from))
            if date_to:
                stmt = stmt.where(PriceRecord.publication_date <= datetime.fromisoformat(date_to))
            stmt = stmt.order_by(desc(PriceRecord.publication_date)).offset(offset).limit(limit)
            results = []
            for record, product, seller_row in session.execute(stmt).all():
                results.append(
                    {
                        "record_id": record.id,
                        "product": _serialize_product(product),
                        "seller": _serialize_seller(seller_row),
                        "amount_minor": record.amount_minor,
                        "currency": record.currency,
                        "price_type": record.price_type,
                        "availability": record.availability,
                        "quantity": record.quantity,
                        "publication_date": record.publication_date.isoformat(),
                        "message_link": record.message_link,
                    }
                )
            return results

    @app.post("/corrections")
    def create_correction(payload: CorrectionRequest) -> dict[str, Any]:
        with get_session_factory()() as session:
            try:
                correction = apply_correction(
                    session,
                    entity_type=payload.entity_type,
                    entity_id=payload.entity_id,
                    field=payload.field,
                    new_value=payload.new_value,
                    corrected_by=payload.corrected_by,
                    note=payload.note,
                )
                session.commit()
            except (LookupError, ValueError) as exc:
                session.rollback()
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {
                "id": correction.id,
                "entity_type": correction.entity_type,
                "entity_id": correction.entity_id,
                "field": correction.field,
                "old_value": correction.old_value,
                "new_value": correction.new_value,
            }

    @app.get("/reports/daily")
    def daily_report(date: str | None = None) -> dict[str, Any]:
        with get_session_factory()() as session:
            return build_daily_report(session, report_date=date).as_dict()

    @app.post("/reports/daily/export")
    def export_daily(date: str | None = None) -> dict[str, Any]:
        with get_session_factory()() as session:
            run = generate_and_store_report(
                session, output_dir=settings.report_dir, report_date=date
            )
            session.commit()
            return {
                "id": run.id,
                "report_date": run.report_date,
                "csv_path": run.csv_path,
                "xlsx_path": run.xlsx_path,
                "summary": run.summary,
            }

    return app


app = create_app()
