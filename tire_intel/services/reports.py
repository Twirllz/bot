"""Daily reporting and CSV/XLSX export."""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from openpyxl import Workbook
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tire_intel.config import Settings, get_settings
from tire_intel.db.schema import PriceRecord, Product, ReportRun, Seller

from .price_intelligence import compare_sellers, market_summary, products_missing_recent_offer


@dataclass(frozen=True)
class DailyReport:
    report_date: str
    generated_at: str
    window_start: str
    window_end: str
    new_products: list[dict]
    new_sellers: list[dict]
    updated_prices: list[dict]
    cheapest_by_product: list[dict]
    price_changes: list[dict]
    no_longer_available: list[dict]

    def as_dict(self) -> dict:
        return {
            "report_date": self.report_date,
            "generated_at": self.generated_at,
            "window_start": self.window_start,
            "window_end": self.window_end,
            "new_products": self.new_products,
            "new_sellers": self.new_sellers,
            "updated_prices": self.updated_prices,
            "cheapest_by_product": self.cheapest_by_product,
            "price_changes": self.price_changes,
            "no_longer_available": self.no_longer_available,
        }


def _window(report_date: str | None, now: datetime | None = None) -> tuple[datetime, datetime, str]:
    now = now or datetime.utcnow()
    if report_date:
        start = datetime.fromisoformat(report_date)
    else:
        start = datetime(now.year, now.month, now.day)
    end = start + timedelta(days=1)
    return start, end, start.date().isoformat()


def _product_label(product: Product) -> str:
    return " ".join(
        part
        for part in [product.brand, product.model, product.dimensions]
        if part and part != "Unknown"
    ) or f"product:{product.id}"


def build_daily_report(
    session: Session,
    *,
    report_date: str | None = None,
    now: datetime | None = None,
    stale_days: int | None = None,
) -> DailyReport:
    """Build the structured daily report for a UTC day window."""
    settings = get_settings()
    stale_days = stale_days if stale_days is not None else settings.stale_listing_days
    start, end, day = _window(report_date, now)

    new_products = [
        {
            "product_id": p.id,
            "brand": p.brand,
            "model": p.model,
            "dimensions": p.dimensions,
            "tire_type": p.tire_type,
            "country": p.country,
            "condition": p.condition,
            "created_at": p.created_at.isoformat() if p.created_at else None,
        }
        for p in session.scalars(
            select(Product).where(Product.created_at >= start, Product.created_at < end)
        )
    ]

    new_sellers = [
        {
            "seller_id": s.id,
            "business_name": s.business_name,
            "telegram_username": s.telegram_username,
            "phone": s.phone,
            "whatsapp": s.whatsapp,
            "location": s.location,
            "source_channel": s.source_channel,
            "created_at": s.created_at.isoformat() if s.created_at else None,
        }
        for s in session.scalars(
            select(Seller).where(Seller.created_at >= start, Seller.created_at < end)
        )
    ]

    updated_rows = session.execute(
        select(PriceRecord, Product, Seller)
        .join(Product, Product.id == PriceRecord.product_id)
        .join(Seller, Seller.id == PriceRecord.seller_id)
        .where(PriceRecord.created_at >= start, PriceRecord.created_at < end)
        .order_by(PriceRecord.created_at.desc())
    ).all()
    updated_prices = [
        {
            "record_id": r.id,
            "product_id": p.id,
            "product": _product_label(p),
            "seller_id": s.id,
            "seller": s.business_name,
            "amount_minor": r.amount_minor,
            "currency": r.currency,
            "price_type": r.price_type,
            "availability": r.availability,
            "publication_date": r.publication_date.isoformat() if r.publication_date else None,
            "message_link": r.message_link,
        }
        for r, p, s in updated_rows
    ]

    # Cheapest seller per product/currency seen in the window.
    seen_pairs: set[tuple[int, str]] = set()
    cheapest_by_product: list[dict] = []
    for r, p, _s in updated_rows:
        key = (p.id, r.currency)
        if key in seen_pairs or r.amount_minor is None or r.currency == "UNKNOWN":
            continue
        seen_pairs.add(key)
        ranking = compare_sellers(session, p.id, r.currency)
        if ranking:
            cheapest_by_product.append(
                {
                    "product_id": p.id,
                    "product": _product_label(p),
                    "currency": r.currency,
                    **ranking[0],
                }
            )

    # Price changes: compare the latest two records per product/seller/currency.
    price_changes: list[dict] = []
    for (product_id, seller_id, currency) in session.execute(
        select(PriceRecord.product_id, PriceRecord.seller_id, PriceRecord.currency)
        .where(PriceRecord.created_at >= start, PriceRecord.created_at < end)
        .where(PriceRecord.amount_minor.is_not(None))
        .distinct()
    ).all():
        history = list(
            session.scalars(
                select(PriceRecord)
                .where(
                    PriceRecord.product_id == product_id,
                    PriceRecord.seller_id == seller_id,
                    PriceRecord.currency == currency,
                    PriceRecord.amount_minor.is_not(None),
                )
                .order_by(PriceRecord.publication_date.desc(), PriceRecord.id.desc())
                .limit(2)
            )
        )
        if len(history) < 2:
            continue
        current, previous = history[0], history[1]
        if current.amount_minor == previous.amount_minor:
            continue
        product = session.get(Product, product_id)
        seller = session.get(Seller, seller_id)
        delta = (current.amount_minor or 0) - (previous.amount_minor or 0)
        price_changes.append(
            {
                "product_id": product_id,
                "product": _product_label(product) if product else str(product_id),
                "seller_id": seller_id,
                "seller": seller.business_name if seller else str(seller_id),
                "currency": currency,
                "old_amount_minor": previous.amount_minor,
                "new_amount_minor": current.amount_minor,
                "delta_minor": delta,
                "direction": "up" if delta > 0 else "down",
                "message_link": current.message_link,
            }
        )

    # No longer available: explicit out_of_stock in window + stale products.
    stale_ids = set(products_missing_recent_offer(session, stale_days=stale_days, now=end))
    no_longer_available: list[dict] = []
    for r, p, s in session.execute(
        select(PriceRecord, Product, Seller)
        .join(Product, Product.id == PriceRecord.product_id)
        .join(Seller, Seller.id == PriceRecord.seller_id)
        .where(PriceRecord.created_at >= start, PriceRecord.created_at < end)
        .where(PriceRecord.availability == "out_of_stock")
    ).all():
        no_longer_available.append(
            {
                "product_id": p.id,
                "product": _product_label(p),
                "seller": s.business_name,
                "reason": "marked_out_of_stock",
                "message_link": r.message_link,
            }
        )
    for product_id in stale_ids:
        product = session.get(Product, product_id)
        if product is None:
            continue
        no_longer_available.append(
            {
                "product_id": product.id,
                "product": _product_label(product),
                "seller": None,
                "reason": f"no_recent_offer_{stale_days}d",
                "message_link": None,
            }
        )

    return DailyReport(
        report_date=day,
        generated_at=(now or datetime.utcnow()).isoformat(),
        window_start=start.isoformat(),
        window_end=end.isoformat(),
        new_products=new_products,
        new_sellers=new_sellers,
        updated_prices=updated_prices,
        cheapest_by_product=cheapest_by_product,
        price_changes=price_changes,
        no_longer_available=no_longer_available,
    )


def export_report(report: DailyReport, output_dir: Path) -> tuple[Path, Path]:
    """Write CSV (one file per section) and a single multi-sheet XLSX."""
    output_dir.mkdir(parents=True, exist_ok=True)
    base = output_dir / f"tire-report-{report.report_date}"
    csv_path = base.with_suffix(".csv")
    xlsx_path = base.with_suffix(".xlsx")

    sections = [
        ("new_products", report.new_products),
        ("new_sellers", report.new_sellers),
        ("updated_prices", report.updated_prices),
        ("cheapest_by_product", report.cheapest_by_product),
        ("price_changes", report.price_changes),
        ("no_longer_available", report.no_longer_available),
    ]

    # Flat CSV: section column + JSON payload keeps it usable without many files.
    with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=["section", "data"])
        writer.writeheader()
        for name, rows in sections:
            for row in rows:
                writer.writerow({"section": name, "data": json.dumps(row, ensure_ascii=False)})
            if not rows:
                writer.writerow({"section": name, "data": "{}"})

    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in sections:
        ws = wb.create_sheet(title=name[:31])
        if rows:
            headers = list(rows[0].keys())
            ws.append(headers)
            for row in rows:
                ws.append([row.get(h) for h in headers])
        else:
            ws.append(["empty"])
            ws.append([True])
    wb.save(xlsx_path)
    return csv_path, xlsx_path


def generate_and_store_report(
    session: Session,
    *,
    output_dir: Path | None = None,
    report_date: str | None = None,
    now: datetime | None = None,
) -> ReportRun:
    """Build, export and record a daily report."""
    settings = get_settings()
    report = build_daily_report(session, report_date=report_date, now=now)
    csv_path, xlsx_path = export_report(report, output_dir or settings.report_dir)
    run = ReportRun(
        report_date=report.report_date,
        csv_path=str(csv_path),
        xlsx_path=str(xlsx_path),
        summary={
            "new_products": len(report.new_products),
            "new_sellers": len(report.new_sellers),
            "updated_prices": len(report.updated_prices),
            "price_changes": len(report.price_changes),
            "no_longer_available": len(report.no_longer_available),
        },
    )
    session.add(run)
    session.flush()
    return run
